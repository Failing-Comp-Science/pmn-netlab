from __future__ import annotations

import hashlib
import logging
import time
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import DEFAULT_DEV_HMAC_SECRET, Settings, settings
from app.db.database import create_db_engine, create_session_factory, is_sqlite_url
from app.db.migrations import run_migrations
from app.db.repository import SessionRepository
from app.logging_config import configure_logging
from app.perf import format_server_timing, start_request_timing
from app.routers.internal import router as internal_router
from app.routers.labs import router as labs_router
from app.routers.sessions import router as sessions_router
from app.runtime.base import RuntimeConfigurationError
from app.services.lab_runtime import LabRuntimeService, build_runtime_provider
from app.services.rate_limiter import DurableRateLimiter

request_logger = logging.getLogger("netlab.http")


def redact_query_string(raw_query: str) -> str:
    """Mask sensitive query parameters from HTTP logs."""
    if not raw_query:
        return ""
    redacted: list[str] = []
    for part in raw_query.split("&"):
        key, sep, _val = part.partition("=")
        if key.lower() in {"ticket", "token", "session_token", "access_token", "flag"} and sep:
            redacted.append(f"{key}=[REDACTED]")
        else:
            redacted.append(part)
    return "&".join(redacted)


def _extract_client_ip(request: Request, trust_proxy: bool) -> str:
    if trust_proxy:
        xff = request.headers.get("x-forwarded-for")
        if xff:
            return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _rate_limit_identity(request: Request, trust_proxy: bool) -> str:
    """Key rate limits by hashed session token when present, else client IP."""
    token = request.headers.get("x-session-token")
    if not token:
        auth = request.headers.get("authorization")
        if auth and auth.lower().startswith("bearer "):
            token = auth[7:].strip()
    if token and token.strip():
        digest = hashlib.sha256(token.strip().encode("utf-8")).hexdigest()[:16]
        return f"tok:{digest}"
    return f"ip:{_extract_client_ip(request, trust_proxy)}"


def _validate_startup_settings(app_settings: Settings) -> None:
    if any(origin.strip() == "*" for origin in app_settings.cors_origins):
        raise RuntimeConfigurationError(
            "Wildcard '*' CORS origin cannot be combined with credentialed requests; "
            "configure explicit allowed origins in NETLAB_CORS_ORIGINS."
        )

    # Rejects dev_stub in production regardless of DB driver
    build_runtime_provider(app_settings)

    if app_settings.environment.strip().lower() == "production":
        if is_sqlite_url(app_settings.database_url):
            raise RuntimeConfigurationError(
                "Refusing to start in production with SQLite. "
                "Configure a Postgres database via NETLAB_DATABASE_URL, POSTGRES_URL, or DATABASE_URL."
            )
        secret = (app_settings.flag_hmac_secret or "").strip()
        if not secret or secret == DEFAULT_DEV_HMAC_SECRET or len(secret) < 32:
            raise RuntimeConfigurationError(
                "Refusing to start in production without a strong NETLAB_FLAG_HMAC_SECRET (32+ chars)."
            )


def create_app(app_settings: Settings = settings) -> FastAPI:
    """Create and configure the stateless FastAPI application instance."""
    configure_logging(app_settings.log_level, app_settings.log_format)
    _validate_startup_settings(app_settings)

    engine = create_db_engine(app_settings.database_url)
    # Never run migrations automatically in production request/startup paths;
    # production uses `python -m scripts.migrate` explicitly at deploy time.
    if app_settings.environment.strip().lower() != "production":
        run_migrations(engine)

    session_factory = create_session_factory(engine)
    repository = SessionRepository(session_factory)
    provider = build_runtime_provider(app_settings, repository=repository)

    @asynccontextmanager
    async def lifespan(_app_instance: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            engine.dispose()

    app = FastAPI(
        title=app_settings.app_name,
        version=app_settings.app_version,
        lifespan=lifespan,
    )

    runtime_service = LabRuntimeService(
        provider=provider,
        repository=repository,
        labs_dir=app_settings.labs_dir,
        max_concurrent_sessions=app_settings.max_concurrent_sessions,
        max_sessions_per_client=app_settings.max_sessions_per_client,
        active_duration_seconds=app_settings.active_duration_seconds,
        provisioning_timeout_seconds=app_settings.provisioning_timeout_seconds,
        reaper_interval_seconds=app_settings.session_reaper_interval_seconds,
        flag_hmac_secret=app_settings.flag_hmac_secret,
    )

    from app.services.task_checker import TaskCheckerService

    app.state.settings = app_settings
    app.state.engine = engine
    app.state.session_repository = repository
    app.state.runtime_service = runtime_service
    app.state.task_checker = TaskCheckerService(
        runtime=runtime_service,
        hmac_secret=app_settings.flag_hmac_secret,
    )
    app.state.rate_limiter = DurableRateLimiter(session_factory=session_factory)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=app_settings.cors_origins,
        allow_origin_regex=app_settings.cors_origin_regex,
        allow_credentials=True,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", "X-Session-Token"],
        expose_headers=["Server-Timing", "ETag"],
        max_age=7200,
    )

    @app.middleware("http")
    async def body_limit_rate_limit_and_log(
        request: Request, call_next
    ) -> Response:  # type: ignore[no-untyped-def]
        timing = start_request_timing()
        start = time.monotonic()
        path = request.url.path
        safe_query = redact_query_string(request.url.query)
        safe_target = f"{path}?{safe_query}" if safe_query else path
        client_ip = _extract_client_ip(request, app_settings.trust_proxy_headers)

        # Enforce request body limit on API POST endpoints
        if request.method == "POST" and path.startswith("/api"):
            content_len = request.headers.get("content-length")
            if content_len and content_len.isdigit():
                if int(content_len) > app_settings.max_request_body_bytes:
                    return JSONResponse(
                        status_code=413,
                        content={"detail": "Request body too large."},
                    )
            body = await request.body()
            if len(body) > app_settings.max_request_body_bytes:
                return JSONResponse(
                    status_code=413,
                    content={"detail": "Request body too large."},
                )

        is_public_read = request.method in {"GET", "HEAD"} and (
            path == "/api/health" or path == "/api/labs" or path.startswith("/api/labs/")
        )
        if app_settings.rate_limit_enabled and path.startswith("/api") and not is_public_read:
            limiter: DurableRateLimiter = request.app.state.rate_limiter
            identity = _rate_limit_identity(request, app_settings.trust_proxy_headers)
            if request.method == "POST" and (
                path == "/api/sessions" or path.endswith("/reset")
            ):
                bucket = "session_write"
                limit = app_settings.rate_limit_session_create_per_minute
            elif request.method == "POST" and path.endswith("/command"):
                bucket = "command_exec"
                limit = app_settings.rate_limit_command_per_minute
            elif request.method == "POST" and path.endswith("/flag"):
                bucket = "flag_submit"
                limit = app_settings.rate_limit_flag_per_minute
            else:
                bucket = "api_general"
                limit = app_settings.rate_limit_api_per_minute

            allowed, retry_after = limiter.check(f"{bucket}:{identity}", limit)
            if not allowed:
                request_logger.warning(
                    "Rate limit exceeded",
                    extra={
                        "method": request.method,
                        "path": path,
                        "status_code": 429,
                        "client_ip": client_ip,
                    },
                )
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Rate limit exceeded. Try again later."},
                    headers={"Retry-After": str(retry_after)},
                )

        response = await call_next(request)
        duration_ms = round((time.monotonic() - start) * 1000, 2)
        response.headers["Server-Timing"] = format_server_timing(duration_ms, timing)
        request_logger.info(
            "%s %s -> %s (%.2fms)",
            request.method,
            safe_target,
            response.status_code,
            duration_ms,
            extra={
                "method": request.method,
                "path": safe_target,
                "status_code": response.status_code,
                "duration_ms": duration_ms,
                "client_ip": client_ip,
            },
        )
        return response

    app.include_router(labs_router)
    app.include_router(sessions_router)
    app.include_router(internal_router)

    @app.get("/health", tags=["health"])
    @app.get("/api/health", tags=["health"])
    async def health() -> dict[str, object]:
        """Return service liveness and runtime metadata."""
        return {
            "status": "ok",
            "service": "netlab-backend",
            "environment": app_settings.environment,
            "runtime_driver": app_settings.runtime_driver,
            "is_real_emulation": provider.is_real_emulation,
        }

    return app


app = create_app()
