"""Errors as application/problem+json (RFC 9457)."""
from __future__ import annotations

import logging
from typing import Any

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

PROBLEM_JSON = "application/problem+json"
TITLES = {400: "Bad Request", 401: "Unauthorized", 404: "Not Found", 405: "Method Not Allowed",
          409: "Conflict", 422: "Unprocessable Content", 500: "Internal Server Error", 503: "Service Unavailable"}

logger = logging.getLogger("schoolsync.errors")


class ApiProblem(Exception):
    def __init__(self, status: int, code: str, detail: str, result: dict[str, Any] | None = None):
        super().__init__(detail)
        self.status, self.code, self.detail, self.result = status, code, detail, result


def not_found(detail: str) -> ApiProblem:
    return ApiProblem(404, "not_found", detail)


def problem_response(status: int, code: str, detail: str, result: dict[str, Any] | None = None) -> JSONResponse:
    body: dict[str, Any] = {
        "type": f"https://schoolsync.example/problems/{code}",
        "title": TITLES.get(status, "Error"),
        "status": status,
        "detail": detail,
    }
    if result is not None:
        body["result"] = result
    return JSONResponse(body, status_code=status, media_type=PROBLEM_JSON)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiProblem)
    async def _api_problem(_: Request, exc: ApiProblem) -> JSONResponse:
        return problem_response(exc.status, exc.code, exc.detail, exc.result)

    @app.exception_handler(RequestValidationError)
    async def _invalid_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        detail = "; ".join(
            ".".join(str(part) for part in error["loc"]) + ": " + error["msg"] for error in exc.errors()
        )
        return problem_response(422, "invalid_request", detail or "The request is invalid.")

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        detail = exc.detail if isinstance(exc.detail, str) else "The request could not be completed."
        return problem_response(exc.status_code, code, detail)

    @app.exception_handler(psycopg.OperationalError)
    async def _database_down(_: Request, exc: psycopg.OperationalError) -> JSONResponse:
        logger.error("database unavailable: %s", exc.__class__.__name__)
        return problem_response(503, "database_unavailable",
                                "The database is unavailable. Check DATABASE_URL and that PostgreSQL is running.")

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error")
        return problem_response(500, "internal_error",
                                "An unexpected error occurred. Quote the X-Request-Id header when reporting it.")
