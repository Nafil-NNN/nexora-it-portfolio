"""Request checks, in order: Origin, session, session reference, CSRF, password gate, input.

Every request that acts under a session names it in `X-Session-Ref`, so that a tab is not
answered, and does not act, under a session it does not know about: all tabs share the cookie.
The check is part of `current_identity` and `verified_identity`. Only `/auth/me`, which is how
the reference is learnt, uses `bootstrap_identity`.

Endpoints take no body parameter of their own. The body is read by `json_body` after the
security checks, so that a refused request is never answered with a validation error.
"""

import hmac
import logging
from collections.abc import Callable
from typing import TypeVar

from fastapi import Depends, Request
from pydantic import BaseModel, ValidationError

from app.auth import sessions
from app.auth.client_ip import client_address, header_address, limit_key
from app.auth.sessions import Identity
from app.errors import (
    ApiError,
    csrf_failed,
    password_change_required,
    session_mismatch,
    unauthenticated,
)

CSRF_HEADER = "x-csrf-token"
SESSION_REF_HEADER = "x-session-ref"
MAX_BODY_BYTES = 16 * 1024

logger = logging.getLogger("nexora.client_ip")

Model = TypeVar("Model", bound=BaseModel)


def cookie_name(secure: bool) -> str:
    return "__Host-nexora_session" if secure else "nexora_session"


def presented_token(request: Request) -> bytes | None:
    name = cookie_name(request.app.state.settings.secure_cookies)
    return sessions.hash_cookie(request.cookies.get(name))


def require_origin(request: Request) -> None:
    """Exactly one Origin header, equal to the configured origin. No Referer fallback."""
    if request.headers.getlist("origin") != [request.app.state.settings.allowed_origin]:
        raise csrf_failed()


def require_csrf(request: Request, identity: Identity) -> None:
    sent = request.headers.get(CSRF_HEADER, "")
    if not hmac.compare_digest(sent.encode("utf-8"), identity.csrf_token.encode("utf-8")):
        raise csrf_failed()


def require_session_ref(request: Request, identity: Identity) -> None:
    """Exactly one header, equal character for character to this session's reference."""
    sent = request.headers.getlist(SESSION_REF_HEADER)
    expected = identity.session_ref.encode("ascii")
    # The length is public, so checking it first gives nothing away and bounds the comparison.
    if (
        len(sent) != 1
        or len(sent[0]) != len(expected)
        or not hmac.compare_digest(sent[0].encode("utf-8"), expected)
    ):
        raise session_mismatch()


def bootstrap_identity(request: Request) -> Identity:
    """Only for `/auth/me`: whatever session the cookie holds, touched if it is due."""
    factory = request.app.state.db
    identity, touch_due = sessions.authenticate(factory, presented_token(request))
    request.state.actor_id = identity.user_id
    if touch_due:
        sessions.touch(factory, identity)
    return identity


def current_identity(request: Request) -> Identity:
    """For reads: the valid session that the request names, touched if it is due."""
    factory = request.app.state.db
    identity, touch_due = sessions.authenticate(factory, presented_token(request))
    require_session_ref(request, identity)
    request.state.actor_id = identity.user_id  # for the audit log
    if touch_due:
        sessions.touch(factory, identity)
    return identity


def verified_identity(request: Request, _origin: None = Depends(require_origin)) -> Identity:
    """For state changes: Origin, session, session reference, then CSRF. A failed check never
    extends the session.
    """
    factory = request.app.state.db
    identity, touch_due = sessions.authenticate(factory, presented_token(request))
    # Before the account is noted: a request naming another session was not made as this
    # account, so its refusal is recorded without an actor.
    require_session_ref(request, identity)
    request.state.actor_id = identity.user_id  # known even if the CSRF check then fails
    require_csrf(request, identity)
    if touch_due:
        sessions.touch(factory, identity)
    return identity


def logout_identity(request: Request, _origin: None = Depends(require_origin)) -> Identity:
    try:
        return verified_identity(request, None)
    except ApiError as error:
        if error.status == 401:
            raise unauthenticated(clear_cookie=True) from None
        raise


def ready_identity(identity: Identity = Depends(current_identity)) -> Identity:
    """For reads by every later feature: refused until a temporary password has been changed."""
    if identity.must_change_password:
        raise password_change_required()
    return identity


def ready_verified_identity(identity: Identity = Depends(verified_identity)) -> Identity:
    """The same gate for state changes."""
    if identity.must_change_password:
        raise password_change_required()
    return identity


def visitor_address(request: Request) -> str:
    """Where a sign-in attempt comes from, as far as the configured proxies can be believed."""
    settings = request.app.state.settings
    peer = request.client.host if request.client else "unknown"
    read = client_address if settings.client_ip_header == "x-forwarded-for" else header_address
    address = read(peer, request.headers.getlist(settings.client_ip_header), settings.trusted_proxies)
    if settings.client_ip_diagnostics:
        logger.warning(
            "client address check: peer=%s x-forwarded-for=%r cf-connecting-ip=%r used=%s",
            peer,
            [value[:200] for value in request.headers.getlist("x-forwarded-for")][:5],
            [value[:60] for value in request.headers.getlist("cf-connecting-ip")][:5],
            address,
        )
    return address


def address_report(request: Request) -> dict:
    """What arrived with this request, told to its sender only. Served only with diagnostics on."""
    headers = ("x-forwarded-for", "cf-connecting-ip", "true-client-ip")
    return {
        "peer": request.client.host if request.client else None,
        "used": visitor_address(request),
        **{name: [value[:200] for value in request.headers.getlist(name)][:5] for name in headers},
    }


def login_gate(request: Request, _origin: None = Depends(require_origin)) -> None:
    """Every sign-in attempt with the right Origin is counted, before anything else is looked at."""
    request.app.state.limits.login_attempt(limit_key(visitor_address(request)))


def _too_large() -> ApiError:
    return ApiError(422, "VALIDATION_ERROR", "Request is too large")


def json_body(model: type[Model], after: Callable, max_bytes: int = MAX_BODY_BYTES) -> Callable:
    """A dependency that runs `after` first, then reads and validates a JSON body."""

    async def read(request: Request, _checked=Depends(after)) -> Model:
        media_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if media_type != "application/json":
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Send application/json")
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > max_bytes:
                raise _too_large()
        try:
            return model.model_validate_json(bytes(data))
        except ValidationError as error:
            details = [
                {"field": ".".join(str(p) for p in e["loc"])[:100] or "body", "message": e["msg"]}
                for e in error.errors(include_input=False, include_url=False, include_context=False)
            ]
            raise ApiError(422, "VALIDATION_ERROR", "Request is invalid", details[:20]) from None

    return read
