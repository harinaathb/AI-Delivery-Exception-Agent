"""Application settings, loaded only from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from urllib.parse import urlparse


def _bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return int(raw)


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return float(raw)


def _list(name: str, default: list[str]) -> list[str]:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return list(default)
    return [part.strip() for part in raw.split(",") if part.strip()]


DEFAULT_TMS_BASE_URL = "https://d2fx6o52qv8n2b.cloudfront.net"


@dataclass
class Settings:
    environment: str = "development"
    database_url: str = "sqlite+aiosqlite:///./data/dev.db"
    log_level: str = "INFO"
    auto_create_tables: bool = True

    # TMS
    tms_base_url: str = DEFAULT_TMS_BASE_URL
    tms_api_key: str = ""
    tms_rate_limit_per_minute: int = 28
    tms_timeout_seconds: float = 10.0
    tms_max_attempts: int = 4
    tms_backoff_base_seconds: float = 0.5
    tms_backoff_cap_seconds: float = 8.0
    tms_allowed_hosts: list[str] = field(default_factory=lambda: ["d2fx6o52qv8n2b.cloudfront.net"])

    # Ingestion
    enable_poller: bool = False
    tms_poll_interval_seconds: int = 60
    tms_poll_status: str = "open"
    tms_poll_per_page: int = 50
    tms_webhook_token: str = ""
    admin_token: str = ""

    # Grader hooks (Phase 2)
    enable_eval_hooks: bool = False
    reminder_poll_interval_seconds: int = 30
    enable_reminder_scheduler: bool = True

    # Hardening (Phase 4)
    max_request_bytes: int = 1_000_000
    data_retention_days: int = 90
    llm_cost_per_call_usd: float = 0.0006

    # LLM (Phase 2)
    llm_provider: str = "mock"
    llm_api_key: str = ""
    llm_model: str = ""
    llm_base_url: str = ""
    llm_timeout_seconds: float = 12.0
    llm_spend_cap_usd_per_day: float = 5.0

    # Security
    encryption_key: str = ""
    pii_hash_pepper: str = "dev-pepper-change-me"
    session_secret: str = ""
    cors_origins: list[str] = field(
        default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"]
    )
    # Ops console bootstrap admin (created at startup when set and missing)
    ops_admin_email: str = ""
    ops_admin_password: str = ""
    # Recovery key for the "Forgot password" form on the ops sign-in page. Empty = reset disabled.
    ops_reset_key: str = ""

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            environment=os.environ.get("ENVIRONMENT", "development"),
            database_url=os.environ.get("DATABASE_URL", "sqlite+aiosqlite:///./data/dev.db"),
            log_level=os.environ.get("LOG_LEVEL", "INFO"),
            auto_create_tables=_bool("AUTO_CREATE_TABLES", True),
            tms_base_url=os.environ.get("TMS_BASE_URL", DEFAULT_TMS_BASE_URL),
            tms_api_key=os.environ.get("TMS_API_KEY", ""),
            tms_rate_limit_per_minute=_int("TMS_RATE_LIMIT_PER_MINUTE", 28),
            tms_timeout_seconds=_float("TMS_TIMEOUT_SECONDS", 10.0),
            tms_max_attempts=_int("TMS_MAX_ATTEMPTS", 4),
            tms_backoff_base_seconds=_float("TMS_BACKOFF_BASE_SECONDS", 0.5),
            tms_backoff_cap_seconds=_float("TMS_BACKOFF_CAP_SECONDS", 8.0),
            tms_allowed_hosts=_list("TMS_ALLOWED_HOSTS", ["d2fx6o52qv8n2b.cloudfront.net"]),
            enable_poller=_bool("ENABLE_POLLER", False),
            tms_poll_interval_seconds=_int("TMS_POLL_INTERVAL_SECONDS", 60),
            tms_poll_status=os.environ.get("TMS_POLL_STATUS", "open"),
            tms_poll_per_page=_int("TMS_POLL_PER_PAGE", 50),
            tms_webhook_token=os.environ.get("TMS_WEBHOOK_TOKEN", ""),
            admin_token=os.environ.get("ADMIN_TOKEN", ""),
            enable_eval_hooks=_bool("ENABLE_EVAL_HOOKS", False),
            reminder_poll_interval_seconds=_int("REMINDER_POLL_INTERVAL_SECONDS", 30),
            enable_reminder_scheduler=_bool("ENABLE_REMINDER_SCHEDULER", True),
            max_request_bytes=_int("MAX_REQUEST_BYTES", 1_000_000),
            data_retention_days=_int("DATA_RETENTION_DAYS", 90),
            llm_cost_per_call_usd=_float("LLM_COST_PER_CALL_USD", 0.0006),
            llm_provider=os.environ.get("LLM_PROVIDER", "mock"),
            llm_api_key=os.environ.get("LLM_API_KEY", ""),
            llm_model=os.environ.get("LLM_MODEL", ""),
            llm_base_url=os.environ.get("LLM_BASE_URL", ""),
            llm_timeout_seconds=_float("LLM_TIMEOUT_SECONDS", 12.0),
            llm_spend_cap_usd_per_day=_float("LLM_SPEND_CAP_USD_PER_DAY", 5.0),
            encryption_key=os.environ.get("ENCRYPTION_KEY", ""),
            pii_hash_pepper=os.environ.get("PII_HASH_PEPPER", "dev-pepper-change-me"),
            session_secret=os.environ.get("SESSION_SECRET", ""),
            cors_origins=_list("CORS_ORIGINS", ["http://localhost:5173", "http://127.0.0.1:5173"]),
            ops_admin_email=os.environ.get("OPS_ADMIN_EMAIL", ""),
            ops_admin_password=os.environ.get("OPS_ADMIN_PASSWORD", ""),
            ops_reset_key=os.environ.get("OPS_RESET_KEY", ""),
        )

    def is_production(self) -> bool:
        return self.environment.lower() == "production"

    def production_problems(self) -> list[str]:
        """Settings that are unsafe in production. Empty list means safe."""
        problems: list[str] = []
        if len(self.session_secret or "") < 16:
            problems.append("SESSION_SECRET must be set to at least 16 characters")
        if not self.encryption_key:
            problems.append("ENCRYPTION_KEY must be set")
        pepper = self.pii_hash_pepper or ""
        if len(pepper) < 16 or pepper == "dev-pepper-change-me":
            problems.append("PII_HASH_PEPPER must be set to a long random value")
        if any(origin.strip() == "*" for origin in self.cors_origins):
            problems.append("CORS_ORIGINS must list explicit origins, not *")
        if self.ops_admin_password and len(self.ops_admin_password) < 12:
            problems.append("OPS_ADMIN_PASSWORD must be at least 12 characters")
        if not self.tms_allowed_hosts:
            problems.append("TMS_ALLOWED_HOSTS must not be empty")
        return problems

    def allowed_tms_hosts(self) -> list[str]:
        hosts = set(self.tms_allowed_hosts)
        if not self.is_production() and self.environment != "test":
            return list(hosts)
        hosts.update({"127.0.0.1", "localhost"}) if self.environment == "test" else None
        return list(hosts)

    def validate_tms_base_url(self, url: str) -> str:
        """Reject any TMS base URL that is not on the allow-list (SSRF guard)."""
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("TMS base URL must be https")
        allowed = set(self.tms_allowed_hosts)
        if self.is_production() or self.environment == "test":
            if parsed.hostname not in allowed:
                raise ValueError(f"TMS host {parsed.hostname!r} is not allowed")
        return url.rstrip("/")
