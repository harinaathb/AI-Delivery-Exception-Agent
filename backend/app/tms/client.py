"""TMS HTTP client: retries with backoff + jitter, Retry-After, shared rate limiter, pagination.

Reads are retried transparently. Writes are executed by ``app.tms.writes.WriteService``
which owns the persisted ledger; this module only offers a single classified attempt
(``send_write_once``) so the ledger can decide between retry, reconcile and stop.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

import httpx

from app.tms.errors import (
    TmsError,
    TmsNotFound,
    TmsUnavailable,
    TmsValidationError,
    tenant_id_from_key,
)
from app.tms.ratelimit import HIGH, LOW, PriorityRateLimiter, get_limiter

DEFAULT_RETRY_AFTER_SECONDS = 60.0


@dataclass(frozen=True)
class WriteActionSpec:
    name: str
    method: str
    path_template: str
    required: tuple[str, ...]
    allowed: tuple[str, ...]

    def path(self, awb: str) -> str:
        return self.path_template.format(awb=awb)


ACTIONS: dict[str, WriteActionSpec] = {
    "reattempt": WriteActionSpec(
        "reattempt",
        "POST",
        "/v1/shipments/{awb}/reattempt",
        required=("date", "slot"),
        allowed=("date", "slot", "note"),
    ),
    "address": WriteActionSpec(
        "address",
        "POST",
        "/v1/shipments/{awb}/address",
        required=("line1", "city", "pincode"),
        allowed=("line1", "landmark", "city", "pincode"),
    ),
    "payment_mode": WriteActionSpec(
        "payment_mode",
        "POST",
        "/v1/shipments/{awb}/payment-mode",
        required=("mode",),
        allowed=("mode",),
    ),
    "rto": WriteActionSpec(
        "rto",
        "POST",
        "/v1/shipments/{awb}/rto",
        required=("reason",),
        allowed=("reason",),
    ),
    "opt_out": WriteActionSpec(
        "opt_out",
        "POST",
        "/v1/shipments/{awb}/opt-out",
        required=(),
        allowed=(),
    ),
}


def parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        seconds = float(value.strip())
    except ValueError:
        return None
    return max(0.0, seconds)


def _error_from_response(status: int, data: Any) -> tuple[str, str]:
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            return str(err.get("code") or f"HTTP_{status}"), str(err.get("message") or "")
    return f"HTTP_{status}", ""


@dataclass
class TmsResponse:
    status: int
    data: dict[str, Any]


@dataclass
class WriteAttemptResult:
    kind: str  # ok | ambiguous | rate_limited | rejected
    status: int | None = None
    data: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    retry_after: float | None = None


class TmsClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        limiter: PriorityRateLimiter | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 10.0,
        max_attempts: int = 4,
        backoff_base: float = 0.5,
        backoff_cap: float = 8.0,
        rate_limit_per_minute: int = 28,
        sleep: Callable[[float], Any] = asyncio.sleep,
        rng: random.Random | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.tenant_id = tenant_id_from_key(api_key)
        self.max_attempts = max(1, max_attempts)
        self.backoff_base = backoff_base
        self.backoff_cap = backoff_cap
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._limiter = limiter or get_limiter(api_key, rate_limit_per_minute)
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout),
            transport=transport,
            headers={"Accept": "application/json", "User-Agent": "dellivery-ndr-agent/0.1"},
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    # --- internals ---------------------------------------------------------

    def _headers(self, *, has_body: bool, idempotency_key: str | None) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self.api_key}"}
        if has_body:
            headers["Content-Type"] = "application/json"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    def compute_backoff(self, attempt: int, retry_after: float | None = None) -> float:
        """Exponential backoff with jitter; never shorter than Retry-After."""
        exp = min(self.backoff_cap, self.backoff_base * (2 ** max(0, attempt - 1)))
        jittered = self._rng.uniform(exp / 2, exp)
        if retry_after is not None:
            return max(jittered, retry_after)
        return jittered

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        priority: str = LOW,
        idempotency_key: str | None = None,
        max_attempts: int | None = None,
    ) -> TmsResponse:
        attempts = max_attempts or self.max_attempts
        last_status: int | None = None
        last_error = ""
        for attempt in range(1, attempts + 1):
            await self._limiter.acquire(priority)
            try:
                resp = await self._http.request(
                    method,
                    path,
                    params=params,
                    json=json_body,
                    headers=self._headers(has_body=json_body is not None, idempotency_key=idempotency_key),
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = f"{type(exc).__name__}"
                if attempt < attempts:
                    await self._sleep(self.compute_backoff(attempt))
                    continue
                raise TmsUnavailable(f"{method} {path} failed: {last_error}") from exc

            status = resp.status_code
            retry_after = parse_retry_after(resp.headers.get("Retry-After"))

            if status == 429:
                await self._limiter.set_cooldown(
                    retry_after if retry_after is not None else DEFAULT_RETRY_AFTER_SECONDS
                )
                last_status = 429
                last_error = "RATE_LIMITED"
                if attempt < attempts:
                    continue
                raise TmsUnavailable(f"{method} {path} rate limited")

            if 500 <= status < 600:
                last_status = status
                data = _safe_json(resp)
                last_error = _error_from_response(status, data)[0]
                if attempt < attempts:
                    await self._sleep(self.compute_backoff(attempt, retry_after))
                    continue
                raise TmsUnavailable(f"{method} {path} failed with {status} after {attempts} attempts")

            data = _safe_json(resp)
            if status >= 400:
                code, message = _error_from_response(status, data)
                if status == 404:
                    raise TmsNotFound(f"{method} {path}: {message or 'not found'}")
                raise TmsValidationError(status, code, message)
            if not isinstance(data, dict):
                raise TmsError(f"{method} {path}: unexpected response shape")
            return TmsResponse(status=status, data=data)

        raise TmsUnavailable(f"{method} {path} failed: {last_error or last_status}")

    # --- reads -------------------------------------------------------------

    async def get_ndr_page(
        self,
        *,
        status: str = "open",
        page: int = 1,
        per_page: int = 50,
        awb: str | None = None,
        priority: str = LOW,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"page": page, "per_page": per_page}
        if awb:
            params["awb"] = awb
        else:
            params["status"] = status
        return (await self._request("GET", "/v1/ndr", params=params, priority=priority)).data

    async def iter_ndr(
        self,
        *,
        status: str = "open",
        per_page: int = 50,
        max_pages: int = 500,
        priority: str = LOW,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield every NDR item across all pages. Follows ``next_page`` until null."""
        page: int | None = 1
        pages = 0
        while page and pages < max_pages:
            data = await self.get_ndr_page(status=status, page=page, per_page=per_page, priority=priority)
            items = data.get("data") or []
            for item in items:
                yield item
            pages += 1
            next_page = data.get("next_page")
            page = int(next_page) if next_page and items else None

    async def get_ndr_for_awb(self, awb: str, *, priority: str = HIGH) -> list[dict[str, Any]]:
        data = await self.get_ndr_page(awb=awb, per_page=50, priority=priority)
        return list(data.get("data") or [])

    async def get_shipment(self, awb: str, *, priority: str = HIGH) -> dict[str, Any]:
        return (await self._request("GET", f"/v1/shipments/{awb}", priority=priority)).data

    async def check_pincode(self, pincode: str, *, priority: str = HIGH) -> dict[str, Any]:
        return (await self._request("GET", f"/v1/pincodes/{pincode}", priority=priority)).data

    # --- sandbox helpers / webhook registration -----------------------------

    async def create_test_ndr(
        self, *, reason_code: str, language: str, customer_name: str, priority: str = HIGH
    ) -> dict[str, Any]:
        return (
            await self._request(
                "POST",
                "/v1/sandbox/ndr",
                json_body={"reason_code": reason_code, "language": language, "customer_name": customer_name},
                priority=priority,
            )
        ).data

    async def register_webhook(self, url: str, *, priority: str = LOW) -> dict[str, Any]:
        return (await self._request("POST", "/v1/webhooks", json_body={"url": url}, priority=priority)).data

    # --- writes: one classified attempt -------------------------------------

    async def send_write_once(
        self,
        action: str,
        awb: str,
        payload: dict[str, Any],
        *,
        idempotency_key: str,
        priority: str = HIGH,
    ) -> WriteAttemptResult:
        """Send one write attempt. No retry here: the ledger decides what to do next."""
        if action not in ACTIONS:
            raise ValueError(f"unknown write action {action!r}")
        spec = ACTIONS[action]
        await self._limiter.acquire(priority)
        try:
            resp = await self._http.request(
                spec.method,
                spec.path(awb),
                json=payload,
                headers=self._headers(has_body=True, idempotency_key=idempotency_key),
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            return WriteAttemptResult(kind="ambiguous", error_code=type(exc).__name__, error_message=str(exc))

        status = resp.status_code
        data = _safe_json(resp)
        retry_after = parse_retry_after(resp.headers.get("Retry-After"))

        if status == 429:
            await self._limiter.set_cooldown(
                retry_after if retry_after is not None else DEFAULT_RETRY_AFTER_SECONDS
            )
            return WriteAttemptResult(kind="rate_limited", status=429, error_code="RATE_LIMITED", retry_after=retry_after)
        if 500 <= status < 600:
            code, message = _error_from_response(status, data)
            return WriteAttemptResult(kind="ambiguous", status=status, error_code=code, error_message=message)
        if status >= 400:
            code, message = _error_from_response(status, data)
            return WriteAttemptResult(kind="rejected", status=status, error_code=code, error_message=message)
        if not isinstance(data, dict):
            return WriteAttemptResult(kind="ambiguous", status=status, error_code="BAD_RESPONSE", error_message="")
        return WriteAttemptResult(kind="ok", status=status, data=data)


def _safe_json(resp: httpx.Response) -> Any:
    try:
        return resp.json() if resp.content else {}
    except ValueError:
        return {}
