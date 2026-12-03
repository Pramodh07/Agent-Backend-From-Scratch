"""Application factory: lifespan, middleware, exception handlers and routing."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.agent.tools.catalog import static_tool_metadata
from app.api.deps import get_request_id
from app.api.routes import approvals, conversations, health, runs, tools
from app.core.config import Settings, get_settings
from app.core.errors import AppError
from app.core.logging import bind_log_context, clear_log_context, configure_logging, get_logger
from app.core.metrics import configure_metrics
from app.core.middleware import RequestContextMiddleware
from app.core.redaction import configure_redaction
from app.core.tracing import init_tracing
from app.db.session import SessionFactory, create_engine, create_session_factory
from app.services.queue import ArqEnqueuer, Enqueuer

_log = get_logger("app")


def create_app(
    settings: Settings | None = None,
    *,
    session_factory: SessionFactory | None = None,
    redis_client: Redis | None = None,
    enqueuer: Enqueuer | None = None,
) -> FastAPI:
    resolved = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(resolved.log_level)
        configure_redaction(
            redact_emails=resolved.redact_emails,
            extra_secrets=[resolved.internal_service_token.get_secret_value()],
        )
        init_tracing(resolved)
        configure_metrics(
            models=resolved.model_prices.keys(),
            tools=[item.name for item in static_tool_metadata()],
        )
        engine = create_engine(resolved.database_url)
        factory = session_factory or create_session_factory(engine)
        client = redis_client or Redis.from_url(resolved.redis_url, decode_responses=True)
        jobs = enqueuer or ArqEnqueuer(resolved.redis_url)
        app.state.settings = resolved
        app.state.engine = engine
        app.state.session_factory = factory
        app.state.redis = client
        app.state.enqueuer = jobs
        app.state.owns_engine = session_factory is None
        app.state.owns_redis = redis_client is None
        app.state.owns_enqueuer = enqueuer is None
        bind_log_context(service=resolved.service_name, env=resolved.app_env)
        _log.info("app.started", env=resolved.app_env, llm_provider=resolved.llm_provider)
        try:
            yield
        finally:
            if app.state.owns_enqueuer:
                await jobs.close()
            if app.state.owns_redis:
                await client.aclose()
            await engine.dispose()
            clear_log_context()
            _log.info("app.stopped")

    app = FastAPI(
        title="Agent Backend",
        version="1.0.0",
        description=(
            "Crash-resumable LLM agent service with native tool calling, human approval, "
            "durable event log, SSE streaming and observability."
        ),
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url=None,
    )
    app.state.settings = resolved
    app.add_middleware(RequestContextMiddleware)

    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            exc.envelope(get_request_id(request)),
            status_code=exc.status_code,
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        details = [
            {
                "location": [str(part) for part in error.get("loc", ())],
                "message": str(error.get("msg", "invalid value")),
                "type": str(error.get("type", "value_error")),
            }
            for error in exc.errors()
        ]
        first = details[0]["message"] if details else "Request validation failed"
        return JSONResponse(
            {
                "error": {
                    "code": "validation_error",
                    "message": first,
                    "request_id": get_request_id(request),
                    "details": {"errors": details},
                }
            },
            status_code=422,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        detail = exc.detail if isinstance(exc.detail, str) else "HTTP error"
        return JSONResponse(
            {
                "error": {
                    "code": "http_error",
                    "message": detail,
                    "request_id": get_request_id(request),
                }
            },
            status_code=exc.status_code,
            headers=exc.headers,
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        _log.exception(
            "unhandled_exception",
            path=request.url.path,
            error_type=type(exc).__name__,
        )
        return JSONResponse(
            {
                "error": {
                    "code": "internal_error",
                    "message": "An internal error occurred",
                    "request_id": get_request_id(request),
                }
            },
            status_code=500,
        )

    app.include_router(health.router)
    app.include_router(conversations.router)
    app.include_router(runs.router)
    app.include_router(approvals.router)
    app.include_router(tools.router)

    @app.get("/", include_in_schema=False)
    async def _root() -> dict[str, Any]:
        return {"service": resolved.service_name, "docs": "/docs", "health": "/health/live"}

    return app


app = create_app()
