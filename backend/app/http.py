"""Error responses and security headers. Nothing here echoes a password, token or SQL value."""

import logging
import re

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException

from app.auth.router import clear_cookie
from app.db.guard import GuardError
from app.errors import ApiError, body

logger = logging.getLogger("nexora")

# The only changes the public demonstration accepts. Any other request that is not a read is
# refused, so a new route stays blocked until it is listed here.
DEMO_ALLOWED = (
    ("POST", re.compile(r"/api/v1/auth/login")),
    ("POST", re.compile(r"/api/v1/auth/demo-login")),
    ("POST", re.compile(r"/api/v1/auth/logout")),
    ("POST", re.compile(r"/api/v1/tickets")),
    ("PUT", re.compile(r"/api/v1/tickets/[0-9]+/assignee")),
    ("POST", re.compile(r"/api/v1/tickets/[0-9]+/status")),
)
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
DOCS_PATHS = ("/docs", "/redoc", "/openapi.json")
API_POLICY = "default-src 'none'; frame-ancestors 'none'"
# For the web client: its own scripts, styles and requests, and nothing from elsewhere.
WEB_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'"
)

# lock_not_available, deadlock_detected, serialization_failure
CONFLICT_STATES = {"55P03", "40P01", "40001"}


def _response(status: int, content: dict, headers: dict | None = None) -> JSONResponse:
    return JSONResponse(content, status_code=status, headers=headers)


def _internal_error(request: Request, error: Exception) -> JSONResponse:
    request.state.error_code = "INTERNAL_ERROR"
    # Only the kind of failure is logged: database messages can contain row values.
    detail = str(error) if isinstance(error, GuardError) else ""
    sqlstate = getattr(getattr(error, "orig", None), "sqlstate", None)
    logger.error(
        "request failed: %s %s %s sqlstate=%s %s",
        request.method, request.url.path, type(error).__name__, sqlstate, detail,
    )
    return _response(500, body("INTERNAL_ERROR", "Something went wrong"))


async def _api_error(request: Request, error: ApiError) -> JSONResponse:
    request.state.error_code = error.code
    headers = {"Retry-After": str(error.retry_after)} if error.retry_after else None
    response = _response(error.status, body(error.code, error.message, error.details), headers)
    if error.clear_cookie:
        clear_cookie(request, response)
    return response


async def _validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
    request.state.error_code = "VALIDATION_ERROR"
    details = [
        {"field": ".".join(str(p) for p in e["loc"])[:100], "message": e["msg"]} for e in error.errors()
    ]
    return _response(422, body("VALIDATION_ERROR", "Request is invalid", details[:20]))


async def _http_error(_request: Request, error: HTTPException) -> JSONResponse:
    code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(error.status_code, "HTTP_ERROR")
    return _response(error.status_code, body(code, str(error.detail)), error.headers)


async def _database_error(request: Request, error: DBAPIError) -> JSONResponse:
    if getattr(error.orig, "sqlstate", None) in CONFLICT_STATES:
        request.state.error_code = "CONCURRENT_UPDATE"
        return _response(409, body("CONCURRENT_UPDATE", "Busy, please try again"))
    return _internal_error(request, error)


async def _pool_exhausted(request: Request, _error: PoolTimeout) -> JSONResponse:
    logger.warning("no database connection free: %s %s", request.method, request.url.path)
    busy = ApiError(429, "RATE_LIMITED", "The service is busy, try again", retry_after=1)
    return await _api_error(request, busy)


def _admin_action(method: str, path: str) -> tuple[str, int | None] | None:
    """The audit action and target id of a request that would change accounts, else None."""
    parts = path.rstrip("/").split("/")[1:]
    if parts[:3] != ["api", "v1", "users"] or method not in ("POST", "PUT", "PATCH", "DELETE"):
        return None
    rest = parts[3:]
    target = None
    if rest and rest[0].isascii() and rest[0].isdigit() and len(rest[0]) <= 18:
        target = int(rest[0])
    if not rest:
        return "user.create", None
    if rest[1:] == ["reset-password"]:
        return "user.password_reset", target
    return "user.update", target


def _record_refusal(scope, status: int) -> None:
    """One audit record for every account change that was not carried out."""
    action = _admin_action(scope["method"], scope["path"])
    if action is None or status < 400:
        return
    state = scope.get("state", {})
    reason = state.get("error_code") or ("METHOD_NOT_ALLOWED" if status == 405 else "HTTP_ERROR")
    scope["app"].state.audit.record(
        action[0], "failed" if status >= 500 else "refused",
        actor_id=state.get("actor_id"), target_id=action[1], reason=reason,
    )


def demo_refuses(method: str, path: str) -> bool:
    if method in READ_METHODS:
        return False
    return not any(method == allowed and pattern.fullmatch(path) for allowed, pattern in DEMO_ALLOWED)


class SecurityMiddleware:
    """Adds security headers, and turns any unexpected failure into a plain 500."""

    def __init__(self, app, *, hsts: bool, demo: bool = False, web: bool = False) -> None:
        self.app = app
        self.hsts = hsts
        self.demo = demo
        self.web = web

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = False
        scope.setdefault("state", {})

        async def send_with_headers(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                _record_refusal(scope, message["status"])
                headers = MutableHeaders(scope=message)
                headers["X-Content-Type-Options"] = "nosniff"
                headers["X-Frame-Options"] = "DENY"
                headers["Referrer-Policy"] = "no-referrer"
                headers["Cache-Control"] = "no-store"
                path = scope["path"]
                if path.startswith("/api/"):
                    headers["Content-Security-Policy"] = API_POLICY
                elif self.web and not path.startswith(DOCS_PATHS):  # the documentation needs more
                    headers["Content-Security-Policy"] = WEB_POLICY
                    # With "no-referrer", Firefox and Safari send "Origin: null" with the
                    # page's own requests, which the Origin check must refuse. "same-origin"
                    # still tells other sites nothing.
                    headers["Referrer-Policy"] = "same-origin"
                    if path.startswith("/assets/") and message["status"] == 200:
                        # Built file names change with their content and hold no user data.
                        headers["Cache-Control"] = "public, max-age=31536000, immutable"
                if self.demo:
                    headers["X-Robots-Tag"] = "noindex, nofollow"
                if self.hsts:
                    headers["Strict-Transport-Security"] = "max-age=31536000"
            await send(message)

        try:
            if self.demo and demo_refuses(scope["method"], scope["path"]):
                scope["state"]["error_code"] = "DEMO_RESTRICTED"
                refusal = body("DEMO_RESTRICTED", "This is turned off in the public demonstration")
                return await _response(403, refusal)(scope, receive, send_with_headers)
            await self.app(scope, receive, send_with_headers)
        except Exception as error:
            if started:
                raise
            await _internal_error(Request(scope), error)(scope, receive, send_with_headers)


def install(app: FastAPI, *, hsts: bool, demo: bool = False, web: bool = False) -> None:
    app.add_exception_handler(ApiError, _api_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(HTTPException, _http_error)
    app.add_exception_handler(DBAPIError, _database_error)
    app.add_exception_handler(PoolTimeout, _pool_exhausted)
    app.add_middleware(SecurityMiddleware, hsts=hsts, demo=demo, web=web)
