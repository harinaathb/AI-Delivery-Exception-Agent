"""OpenAI-compatible chat completions provider (structured JSON output).

Used only when LLM_PROVIDER is set to a non-mock value and a key is present.
The customer text passed in is already masked by the orchestrator.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from pydantic import ValidationError

from app.llm.base import AgentDecision, LlmError

_PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "system_v1.md"
_PROMPT_VERSION = "system_v1"


def load_system_prompt() -> str:
    return _PROMPT_PATH.read_text(encoding="utf-8")


class OpenAiCompatProvider:
    name = "openai_compat"
    is_remote = True

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout: float = 12.0,
        transport: httpx.AsyncBaseTransport | None = None,
        cost_per_call_usd: float = 0.0006,
        spend_cap_usd_per_day: float = 5.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self._transport = transport
        self._system = load_system_prompt()
        self.cost_per_call_usd = max(0.0, cost_per_call_usd)
        self.spend_cap_usd_per_day = max(0.0, spend_cap_usd_per_day)
        self._spent_day = ""
        self._spent_usd = 0.0

    def _check_spend_cap(self) -> None:
        day = datetime.now(UTC).date().isoformat()
        if day != self._spent_day:
            self._spent_day = day
            self._spent_usd = 0.0
        if self.spend_cap_usd_per_day > 0 and self._spent_usd + self.cost_per_call_usd > self.spend_cap_usd_per_day:
            raise LlmError("LLM daily spend cap reached")

    @property
    def spent_usd_today(self) -> float:
        if datetime.now(UTC).date().isoformat() != self._spent_day:
            return 0.0
        return self._spent_usd

    def _endpoint(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        if self.base_url.endswith("/v1"):
            return f"{self.base_url}/chat/completions"
        return f"{self.base_url}/v1/chat/completions"

    async def decide(
        self,
        *,
        text: str,
        language: str,
        state: str,
        context: dict[str, Any],
    ) -> AgentDecision:
        self._check_spend_cap()
        user_payload = {
            "state": state,
            "language": language,
            "context": context,
            "customer_message": text,
            "output": "JSON object only",
        }
        body = {
            "model": self.model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": self._system},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
            ],
        }
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(self.timeout), transport=self._transport) as http:
                resp = await http.post(
                    self._endpoint(),
                    json=body,
                    headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                )
        except httpx.TimeoutException as exc:
            raise LlmError("LLM timeout") from exc
        except httpx.HTTPError as exc:
            raise LlmError(f"LLM request failed: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise LlmError(f"LLM returned HTTP {resp.status_code}")
        try:
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            parsed = json.loads(content) if isinstance(content, str) else content
            decision = AgentDecision.model_validate(parsed)
            self._spent_usd += self.cost_per_call_usd
            return decision
        except (ValueError, KeyError, IndexError, TypeError, ValidationError) as exc:
            raise LlmError("LLM returned invalid JSON") from exc
