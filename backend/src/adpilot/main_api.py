"""FastAPI application factory (process role: api)."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from adpilot.core.config import Settings, get_settings
from adpilot.core.db import get_database
from adpilot.core.errors import install_error_handlers
from adpilot.core.ids import new_id
from adpilot.core.logging import configure_logging
from adpilot.core.readiness import check_readiness
from adpilot.core.security.jwt import JwtVerifier
from adpilot.core.telemetry import configure_telemetry

_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")


def create_app(settings: Settings | None = None, verifier: JwtVerifier | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        from adpilot.core.jobs import job_app

        async with job_app.open_async():
            yield
        await get_database().dispose()

    app = FastAPI(
        title="Kampely API", version="0.1.0", lifespan=lifespan, docs_url=None if settings.is_production else "/docs"
    )
    app.state.settings = settings
    app.state.jwt_verifier = verifier or JwtVerifier(
        issuer=settings.oidc_issuer,
        audience=settings.oidc_audience,
        jwks_url=settings.oidc_jwks_url,
        algorithms=settings.oidc_allowed_algs,
        leeway_seconds=settings.oidc_leeway_seconds,
    )
    install_error_handlers(app)

    @app.middleware("http")
    async def request_id(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        incoming = request.headers.get("x-request-id", "")
        request.state.request_id = incoming if _REQUEST_ID.match(incoming) else str(new_id())
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    async def readyz() -> Response:
        result = await check_readiness(get_database())
        return JSONResponse(result.body(), status_code=result.http_status)

    from adpilot.modules.audit.api import router as audit_router
    from adpilot.modules.clients.api import router as clients_router
    from adpilot.modules.tenancy.api import router as tenancy_router
    from adpilot.workflows.engine.api import router as workflows_router

    for router in (tenancy_router, clients_router, audit_router, workflows_router):
        app.include_router(router)

    configure_telemetry(settings, app=app, engine=get_database().engine)
    return app


def app() -> FastAPI:  # uvicorn --factory adpilot.main_api:app
    return create_app()
