from uuid import uuid4

from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from .models import ApiError


class Error(Exception):
    def __init__(self, code, status=409, **details):
        super().__init__(code)
        self.code, self.status, self.details = code, status, details


def install(app):
    @app.middleware("http")
    async def request_id(request, call_next):
        request.state.request_id = uuid4().hex
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        return response

    @app.exception_handler(Error)
    async def handle(request, exc):
        body = ApiError(
            code=exc.code,
            message=exc.code.replace("_", " "),
            details=exc.details,
            request_id=request.state.request_id,
        )
        return JSONResponse(body.model_dump(), exc.status)

    @app.exception_handler(RequestValidationError)
    async def validation(request, exc):
        return await handle(
            request,
            Error("invalid_input", 422, fields=[e["loc"] for e in exc.errors()]),
        )

    @app.exception_handler(HTTPException)
    async def http(request, exc):
        return await handle(request, Error("http_error", exc.status_code))
