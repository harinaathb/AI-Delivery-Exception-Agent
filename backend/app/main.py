"""FastAPI application entry point.

Routes: health, readiness, TMS webhook hint, manual poll trigger, customer chat
(tokenised link), grader eval hooks (behind ENABLE_EVAL_HOOKS), and the ops
console API (auth, conversations, takeover, metrics, brand config).
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Header, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.orchestrator import Orchestrator
from app.auth import ensure_admin
from app.config import Settings
from app.context import AppContext
from app.db import create_engine_and_session
from app.llm import build_llm
from app.logging import configure_logging, get_logger, request_id_var
from app.models import Base
from app.routes import chat as chat_routes
from app.routes import ops as ops_routes
from app.tms.client import TmsClient
from app.tms.errors import TmsError
from app.tms.ingestion import handle_webhook_hint, poll_ndrs
from app.tms.writes import WriteService

log = get_logger("app.api")

SERVICE_NAME = "dellivery-ndr-agent"
SERVICE_VERSION = "0.3.0"


def _token_ok(expected: str, supplied: str | None) -> bool:
    if not expected or not supplied:
        return False
    return hmac.compare_digest(expected, supplied)


async def _poller_loop(app: FastAPI) -> None:
    settings: Settings = app.state.settings
    while True:
        try:
            client: TmsClient | None = app.state.tms_client
            if client is not None:
                stats = await poll_ndrs(
                    client,
                    app.state.session_factory,
                    status=settings.tms_poll_status,
                    per_page=settings.tms_poll_per_page,
                )
                if stats.pages:
                    log.info(
                        "poller_cycle",
                        extra={
                            "pages": stats.pages,
                            "seen": stats.seen,
                            "created": stats.created,
                            "duplicates": stats.duplicates,
                        },
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # keep the loop alive; log a redacted summary
            log.warning("poller_error", extra={"error": type(exc).__name__, "detail": str(exc)})
        await asyncio.sleep(settings.tms_poll_interval_seconds)


async def _reconcile_loop(app: FastAPI) -> None:
    """Resolve ledger rows left pending/in_flight/unknown (restart safety)."""
    client: TmsClient | None = app.state.tms_client
    if client is None:
        return
    try:
        service = WriteService(client, app.state.session_factory)
        resolved = await service.reconcile_pending()
        if resolved:
            log.info("reconcile_pending_done", extra={"resolved": resolved})
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.warning("reconcile_pending_error", extra={"error": type(exc).__name__})


async def _reminder_loop(app: FastAPI) -> None:
    ctx: AppContext = app.state.ctx
    while True:
        try:
            acted = await ctx.orchestrator.run_reminders()
            if acted:
                log.info("reminder_cycle", extra={"acted": acted})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("reminder_error", extra={"error": type(exc).__name__})
        await asyncio.sleep(ctx.settings.reminder_poll_interval_seconds)


def create_app(
    settings: Settings | None = None,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    tms_client: TmsClient | None = None,
    tms_client_factory: Any = None,
) -> FastAPI:
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        configure_logging(settings.log_level)
        problems = settings.production_problems()
        if problems:
            if settings.is_production():
                raise RuntimeError("Unsafe production settings: " + "; ".join(problems))
            log.warning("unsafe_settings", extra={"problems": problems})
        engine = None
        factory = session_factory
        if factory is None:
            engine, factory = create_engine_and_session(settings)
            if settings.auto_create_tables:
                async with engine.begin() as conn:
                    await conn.run_sync(Base.metadata.create_all)
        app.state.settings = settings
        app.state.engine = engine
        app.state.session_factory = factory
        app.state.tms_client = tms_client
        if tms_client is None and settings.tms_api_key:
            app.state.tms_client = TmsClient(
                base_url=settings.tms_base_url,
                api_key=settings.tms_api_key,
                timeout=settings.tms_timeout_seconds,
                max_attempts=settings.tms_max_attempts,
                backoff_base=settings.tms_backoff_base_seconds,
                backoff_cap=settings.tms_backoff_cap_seconds,
                rate_limit_per_minute=settings.tms_rate_limit_per_minute,
            )
        llm = build_llm(settings)
        orchestrator = Orchestrator(factory, llm, settings=settings)
        app.state.ctx = AppContext(
            settings=settings,
            session_factory=factory,
            llm=llm,
            orchestrator=orchestrator,
            default_tms_client=app.state.tms_client,
        )
        if tms_client_factory is not None:
            app.state.ctx.client_factory = tms_client_factory
        try:
            await ensure_admin(factory, settings)
        except Exception as exc:
            log.warning("admin_seed_error", extra={"error": type(exc).__name__})
        bg_tasks: list[asyncio.Task] = []
        if app.state.tms_client is not None:
            bg_tasks.append(asyncio.create_task(_reconcile_loop(app)))
            if settings.enable_poller:
                bg_tasks.append(asyncio.create_task(_poller_loop(app)))
        if settings.enable_reminder_scheduler and not settings.environment == "test":
            bg_tasks.append(asyncio.create_task(_reminder_loop(app)))
        log.info(
            "startup",
            extra={
                "service": SERVICE_NAME,
                "version": SERVICE_VERSION,
                "environment": settings.environment,
                "poller": bool(settings.enable_poller and app.state.tms_client is not None),
                "tms_configured": app.state.tms_client is not None,
            },
        )
        try:
            yield
        finally:
            for task in bg_tasks:
                task.cancel()
            for task in bg_tasks:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            if app.state.tms_client is not None and tms_client is None:
                await app.state.tms_client.aclose()
            if engine is not None:
                await engine.dispose()
            log.info("shutdown")

    app = FastAPI(
        title="Dellivery NDR Agent",
        version=SERVICE_VERSION,
        lifespan=lifespan,
        docs_url="/docs" if not settings.is_production() else None,
        redoc_url=None,
    )
    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.tms_client = tms_client

    app.include_router(chat_routes.router)
    app.include_router(ops_routes.router)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", "If-Match", "X-CSRF-Token", "X-Request-ID"],
    )

    def _security_headers(response: JSONResponse) -> JSONResponse:
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        return response

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:16]
        token = request_id_var.set(rid)
        started = time.perf_counter()
        try:
            try:
                declared = int(request.headers.get("content-length") or 0)
            except ValueError:
                declared = 0
            if declared > settings.max_request_bytes:
                too_big = JSONResponse(
                    {"detail": {"code": "PAYLOAD_TOO_LARGE", "message": "Request body is too large."}},
                    status_code=413,
                )
                too_big.headers["X-Request-ID"] = rid
                return _security_headers(too_big)
            response = await call_next(request)
        except Exception:
            log.exception("request_error", extra={"method": request.method, "path": request.url.path})
            raise
        finally:
            request_id_var.reset(token)
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        response.headers["X-Request-ID"] = rid
        _security_headers(response)
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        log.info(
            "request",
            extra={
                "request_id": rid,
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "ms": elapsed_ms,
            },
        )
        return response

    def _client(request: Request) -> TmsClient:
        client: TmsClient | None = request.app.state.tms_client
        if client is None:
            raise _http_error(503, "TMS_NOT_CONFIGURED", "TMS API key is not configured.")
        return client

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"status": "ok", "service": SERVICE_NAME, "version": SERVICE_VERSION}

    @app.get("/readyz")
    async def readyz(request: Request) -> JSONResponse:
        factory: async_sessionmaker[AsyncSession] | None = request.app.state.session_factory
        if factory is None:
            return JSONResponse({"status": "not_ready", "reason": "database not initialised"}, status_code=503)
        try:
            async with factory() as session:
                await session.execute(text("SELECT 1"))
        except Exception as exc:
            log.warning("readyz_db_error", extra={"error": type(exc).__name__})
            return JSONResponse({"status": "not_ready", "reason": "database unavailable"}, status_code=503)
        return JSONResponse({"status": "ready"})

    @app.post("/api/webhooks/tms")
    async def tms_webhook(
        request: Request,
        x_webhook_token: str | None = Header(default=None, alias="X-Webhook-Token"),
    ) -> JSONResponse:
        cfg: Settings = request.app.state.settings
        if not cfg.tms_webhook_token:
            raise _http_error(503, "WEBHOOK_DISABLED", "Webhook endpoint is disabled.")
        if not _token_ok(cfg.tms_webhook_token, x_webhook_token):
            raise _http_error(401, "BAD_WEBHOOK_TOKEN", "Invalid webhook token.")
        try:
            payload = await request.json()
        except Exception:
            payload = None
        client = _client(request)
        result = await handle_webhook_hint(payload, client, request.app.state.session_factory)
        return JSONResponse(
            {"accepted": result.accepted, "created": result.created, "reason": result.reason}, status_code=200
        )

    @app.post("/api/admin/ingest/poll")
    async def admin_poll(
        request: Request,
        x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
    ) -> dict[str, Any]:
        cfg: Settings = request.app.state.settings
        if not cfg.admin_token:
            raise _http_error(503, "ADMIN_DISABLED", "Admin ingest endpoint is disabled.")
        if not _token_ok(cfg.admin_token, x_admin_token):
            raise _http_error(401, "BAD_ADMIN_TOKEN", "Invalid admin token.")
        client = _client(request)
        try:
            stats = await poll_ndrs(
                client,
                request.app.state.session_factory,
                status=cfg.tms_poll_status,
                per_page=cfg.tms_poll_per_page,
            )
        except TmsError as exc:
            raise _http_error(502, "TMS_UNAVAILABLE", "TMS poll failed.") from exc
        return {
            "pages": stats.pages,
            "seen": stats.seen,
            "created": stats.created,
            "duplicates": stats.duplicates,
        }

    return app


def _http_error(status_code: int, code: str, message: str) -> Exception:
    from fastapi import HTTPException

    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


app = create_app()
