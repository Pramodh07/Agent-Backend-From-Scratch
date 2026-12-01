"""Health, readiness, metrics and identity endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from app.api.deps import ApiKeyDep
from app.core.metrics import render_metrics
from app.schemas.common import HealthCheck, WhoAmI

router = APIRouter()


@router.get("/health/live", response_model=HealthCheck, tags=["health"])
async def live() -> HealthCheck:
    return HealthCheck(status="ok")


@router.get("/health/ready", response_model=HealthCheck, tags=["health"])
async def ready(request: Request) -> Response:
    checks: dict[str, str] = {}
    ok = True
    try:
        from app.db.session import ping_database

        await ping_database(request.app.state.engine)
        checks["database"] = "ok"
    except Exception as exc:  # pragma: no cover - exercised with broken services
        ok = False
        checks["database"] = f"error: {type(exc).__name__}"
    try:
        await request.app.state.redis.ping()
        checks["redis"] = "ok"
    except Exception as exc:  # pragma: no cover - exercised with broken services
        ok = False
        checks["redis"] = f"error: {type(exc).__name__}"
    payload = HealthCheck(status="ok" if ok else "unavailable", checks=checks)
    return JSONResponse(payload.model_dump(), status_code=200 if ok else 503)


@router.get("/metrics", include_in_schema=False)
async def metrics(request: Request) -> Response:
    if not request.app.state.settings.metrics_enabled:
        return Response(status_code=404)
    payload, content_type = render_metrics()
    return Response(content=payload, media_type=content_type)


@router.get("/v1/whoami", response_model=WhoAmI, tags=["auth"])
async def whoami(api_key: ApiKeyDep) -> WhoAmI:
    return WhoAmI(
        id=api_key.id,
        name=api_key.name,
        prefix=api_key.prefix,
        created_at=api_key.created_at,
    )
