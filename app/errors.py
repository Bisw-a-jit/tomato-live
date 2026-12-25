"""Every error leaves the API as {"error": {"code", "message", "details"}}."""
from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException


from pydantic import BaseModel


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: list | None = None


class ErrorResponse(BaseModel):
    """Every non-2xx response has exactly this shape."""
    error: ErrorDetail


# attached to every route in the OpenAPI docs, so /docs shows our real error format
DOC_RESPONSES = {code: {"model": ErrorResponse, "description": text} for code, text in {
    401: "Missing or invalid token", 403: "Not allowed for this role or this order", 404: "Not found",
    409: "Conflict (illegal state change, expired offer, ...)", 422: "Validation error",
    429: "Rate limited"}.items()}


class AppError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message


def _reply(status, code, message, details=None):
    body = {"error": {"code": code, "message": message, "details": details}}
    return JSONResponse(jsonable_encoder(body), status_code=status)


def install(app: FastAPI):
    @app.exception_handler(AppError)
    async def app_error(_, e: AppError):
        return _reply(e.status, e.code, e.message)

    @app.exception_handler(RequestValidationError)
    async def invalid(_, e: RequestValidationError):
        details = [{"field": ".".join(map(str, x["loc"])), "message": x["msg"]} for x in e.errors()]
        return _reply(422, "VALIDATION_ERROR", "Invalid request", details)

    @app.exception_handler(HTTPException)
    async def http_error(_, e: HTTPException):
        return _reply(e.status_code, "HTTP_ERROR", str(e.detail))

    @app.exception_handler(Exception)
    async def crash(_, e: Exception):
        return _reply(500, "INTERNAL_ERROR", "Something went wrong")
