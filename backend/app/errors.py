"""One error shape for the whole API, with messages that never repeat submitted values."""


class ApiError(Exception):
    """An expected failure that is turned into the standard error response."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        details: list[dict[str, str]] | None = None,
        *,
        retry_after: int | None = None,
        clear_cookie: bool = False,
    ) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or []
        self.retry_after = retry_after
        self.clear_cookie = clear_cookie


def body(code: str, message: str, details: list[dict[str, str]] | None = None) -> dict:
    return {"error": {"code": code, "message": message, "details": details or []}}


def unauthenticated(*, clear_cookie: bool = False) -> ApiError:
    return ApiError(401, "UNAUTHENTICATED", "Sign in is required", clear_cookie=clear_cookie)


def invalid_credentials() -> ApiError:
    # The same answer for unknown email, wrong password, locked and inactive accounts.
    return ApiError(401, "INVALID_CREDENTIALS", "Email or password is incorrect")


def csrf_failed() -> ApiError:
    return ApiError(403, "CSRF_FAILED", "Request could not be verified")


def session_mismatch() -> ApiError:
    """The cookie's session is not the one the request names. The cookie is left alone."""
    return ApiError(409, "SESSION_MISMATCH", "The session in use has changed")


def password_change_required() -> ApiError:
    return ApiError(403, "PASSWORD_CHANGE_REQUIRED", "Change your password first")


def forbidden() -> ApiError:
    return ApiError(403, "FORBIDDEN", "You are not allowed to do this")


def not_found() -> ApiError:
    return ApiError(404, "NOT_FOUND", "Not found")


def conflict(code: str, message: str) -> ApiError:
    return ApiError(409, code, message)


def concurrent_update() -> ApiError:
    return ApiError(409, "CONCURRENT_UPDATE", "Busy, please try again")


def rate_limited(retry_after: int) -> ApiError:
    return ApiError(429, "RATE_LIMITED", "Too many attempts, try again later", retry_after=retry_after)


def invalid_input(field: str, message: str) -> ApiError:
    return ApiError(422, "VALIDATION_ERROR", "Request is invalid", [{"field": field, "message": message}])
