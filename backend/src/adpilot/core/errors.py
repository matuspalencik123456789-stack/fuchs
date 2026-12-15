"""Typed domain errors mapped to RFC 9457 problem+json (API_DESIGN.md §2)."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

PROBLEM_BASE = "https://docs.kampely.example/problems/"


class DomainError(Exception):
    status = 400
    code = "error"
    title = "Error"

    def __init__(self, detail: str = "", *, code: str | None = None, errors: list[dict[str, Any]] | None = None):
        super().__init__(detail)
        self.detail = detail
        if code:
            self.code = code
        self.errors = errors or []


class NotFound(DomainError):
    status, code, title = 404, "not_found", "Not found"


class Unauthenticated(DomainError):
    status, code, title = 401, "unauthenticated", "Authentication required"


class PermissionDenied(DomainError):
    status, code, title = 403, "permission_denied", "Permission denied"


class Conflict(DomainError):
    status, code, title = 409, "conflict", "Conflict"


class PreconditionFailed(DomainError):
    status, code, title = 412, "precondition_failed", "Precondition failed"


class ValidationFailed(DomainError):
    status, code, title = 422, "validation_failed", "Validation failed"


class InvalidStateTransition(Conflict):
    code, title = "invalid_state_transition", "Invalid state transition"


def _problem(
    request: Request, status: int, title: str, code: str, detail: str, errors: list[dict[str, Any]]
) -> JSONResponse:
    body: dict[str, Any] = {
        "type": PROBLEM_BASE + code.replace(".", "-"),
        "title": title,
        "status": status,
        "detail": detail,
        "instance": request.url.path,
        "code": code,
        "request_id": getattr(request.state, "request_id", ""),
    }
    if errors:
        body["errors"] = errors
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return JSONResponse(body, status_code=status, media_type="application/problem+json", headers=headers)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def _domain(request: Request, exc: DomainError) -> JSONResponse:
        return _problem(request, exc.status, exc.title, exc.code, exc.detail, exc.errors)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {"field": ".".join(str(p) for p in e["loc"][1:]), "code": e["type"], "message": e["msg"]}
            for e in exc.errors()
        ]
        return _problem(request, 422, "Validation failed", "validation_failed", "Request validation failed", errors)
