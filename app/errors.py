"""Every error leaves the API as {"error": {"code", "message", "details"}}."""
from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException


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
