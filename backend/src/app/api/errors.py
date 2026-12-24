"""The API error shape (design section 4): `{"error": {"code", "message", "fields"?}}`.

Routes and services raise `ApiError`; the handlers installed by `install_error_handlers`
turn it, FastAPI's request validation errors, and Starlette HTTP errors into that shape.
Messages are short English strings for developers; the Mini App localises by `code`.
"""

from __future__ import annotations

import enum
from collections.abc import Mapping, Sequence
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.logging import get_logger

log = get_logger(__name__)


class ErrorCode(enum.StrEnum):
    UNAUTHORIZED = "unauthorized"
    NOT_ALLOWED = "not_allowed"
    START_BOT_FIRST = "start_bot_first"
    NOT_FOUND = "not_found"
    METHOD_NOT_ALLOWED = "method_not_allowed"
    GARMIN_NOT_CONNECTED = "garmin_not_connected"
    VALIDATION_ERROR = "validation_error"
    INVALID_KEY = "invalid_key"
    PAYLOAD_TOO_LARGE = "payload_too_large"
    UPSTREAM_UNAVAILABLE = "upstream_unavailable"
    INTERNAL_ERROR = "internal_error"


_STATUS: dict[ErrorCode, int] = {
    ErrorCode.UNAUTHORIZED: 401,
    ErrorCode.NOT_ALLOWED: 403,
    ErrorCode.START_BOT_FIRST: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.METHOD_NOT_ALLOWED: 405,
    ErrorCode.GARMIN_NOT_CONNECTED: 409,
    ErrorCode.PAYLOAD_TOO_LARGE: 413,
    ErrorCode.VALIDATION_ERROR: 422,
    ErrorCode.INVALID_KEY: 422,
    ErrorCode.INTERNAL_ERROR: 500,
    ErrorCode.UPSTREAM_UNAVAILABLE: 502,
}


class ApiError(Exception):
    """An error with a contract code; the HTTP status follows from the code."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        fields: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.fields = dict(fields) if fields else None

    @property
    def status_code(self) -> int:
        return _STATUS[self.code]


def validation_error(message: str, **fields: str) -> ApiError:
    return ApiError(ErrorCode.VALIDATION_ERROR, message, fields=fields or None)


def not_found(message: str = "not found") -> ApiError:
    return ApiError(ErrorCode.NOT_FOUND, message)


def error_body(code: str, message: str, fields: Mapping[str, str] | None = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if fields:
        error["fields"] = dict(fields)
    return {"error": error}


def error_response(error: ApiError) -> JSONResponse:
    headers = {"WWW-Authenticate": "tma"} if error.code is ErrorCode.UNAUTHORIZED else None
    return JSONResponse(
        status_code=error.status_code,
        content=error_body(error.code.value, error.message, error.fields),
        headers=headers,
    )


def _field_path(loc: Sequence[Any]) -> str:
    """`("body", "data", "age")` -> `data.age`; `("query", "from")` -> `from`."""
    parts = [str(part) for part in loc]
    if parts and parts[0] in {"body", "query", "path", "header", "cookie"}:
        parts = parts[1:]
    return ".".join(parts) or "body"


def fields_from_validation(errors: Sequence[Any]) -> dict[str, str]:
    """First message per field. Never echoes the rejected input (it may be a secret)."""
    fields: dict[str, str] = {}
    for err in errors:
        if not isinstance(err, Mapping):
            continue
        path = _field_path(err.get("loc", ()))
        message = str(err.get("msg", "invalid"))
        fields.setdefault(path, message)
    return fields


async def _api_error_handler(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)
    return error_response(exc)


async def _validation_handler(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    fields = fields_from_validation(exc.errors())
    return error_response(ApiError(ErrorCode.VALIDATION_ERROR, "invalid request", fields=fields))


async def _http_handler(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    if exc.status_code == 404:
        return error_response(not_found())
    if exc.status_code == 405:
        return error_response(ApiError(ErrorCode.METHOD_NOT_ALLOWED, "method not allowed"))
    if exc.status_code == 413:
        return error_response(ApiError(ErrorCode.PAYLOAD_TOO_LARGE, "payload too large"))
    if exc.status_code == 401:
        return error_response(ApiError(ErrorCode.UNAUTHORIZED, "unauthorized"))
    code = "bad_request" if exc.status_code < 500 else "internal_error"
    return JSONResponse(
        status_code=exc.status_code,
        content=error_body(code, str(exc.detail)),
        headers=getattr(exc, "headers", None),
    )


async def _unhandled_handler(_request: Request, exc: Exception) -> JSONResponse:
    log.exception("api.unhandled_error", error_type=type(exc).__name__)
    return JSONResponse(
        status_code=500, content=error_body(ErrorCode.INTERNAL_ERROR.value, "internal error")
    )


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _api_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_handler)
    app.add_exception_handler(StarletteHTTPException, _http_handler)
    app.add_exception_handler(Exception, _unhandled_handler)
