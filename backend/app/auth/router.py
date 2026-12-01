"""POST /auth/login, /auth/logout, /auth/change-password and GET /auth/me.

In a demonstration with quick sign-in turned on, GET /auth/demo-accounts lists the accounts that
may be entered without a password, and POST /auth/demo-login enters one of them by role.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app import seed_data
from app.auth import service
from app.auth.dependencies import (
    CSRF_HEADER,
    bootstrap_identity,
    cookie_name,
    json_body,
    login_gate,
    logout_identity,
    presented_token,
    require_origin,
    verified_identity,
)
from app.auth.passwords import MAX_LENGTH
from app.auth.sessions import Identity
from app.errors import ApiError

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

# The only accounts that can ever be entered without a password, one for each role offered.
# Fixed here: a request names a role, never an account.
QUICK_ACCOUNTS = {
    account.role: account
    for account in seed_data.ACCOUNTS
    if account.key in ("admin", "farid", "aina")
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


def _printable(value: str) -> str:
    if not value.isprintable():
        raise ValueError("Contains characters that are not allowed")
    return value


class LoginRequest(_Strict):
    email: Annotated[str, Field(min_length=1, max_length=254)]
    password: Annotated[str, Field(min_length=1, max_length=MAX_LENGTH)]

    @field_validator("email")
    @classmethod
    def _normalize(cls, value: str) -> str:
        return _printable(value.strip().lower())


class DemoLoginRequest(_Strict):
    role: Literal["admin", "it_support", "employee"]


class DemoAccountOut(BaseModel):
    role: str
    full_name: str


class DemoAccountsOut(BaseModel):
    accounts: list[DemoAccountOut]


class ChangePasswordRequest(_Strict):
    current_password: Annotated[str, Field(min_length=1, max_length=MAX_LENGTH)]
    new_password: str  # its rules are checked by the service, with field messages


class UserOut(BaseModel):
    id: int
    email: str
    full_name: str
    role: str
    must_change_password: bool


class SignedInOut(BaseModel):
    user: UserOut
    csrf_token: str
    session_ref: str


def _set_cookie(request: Request, response: Response, value: str) -> None:
    secure = request.app.state.settings.secure_cookies
    response.set_cookie(
        cookie_name(secure), value, path="/", secure=secure, httponly=True, samesite="lax"
    )


def clear_cookie(request: Request, response: Response) -> None:
    secure = request.app.state.settings.secure_cookies
    response.delete_cookie(
        cookie_name(secure), path="/", secure=secure, httponly=True, samesite="lax"
    )


def _signed_in(request: Request, response: Response, result: service.SignedIn) -> SignedInOut:
    _set_cookie(request, response, result.session.cookie_value)
    user = result.user
    return SignedInOut(
        user=UserOut(
            id=user.id, email=user.email, full_name=user.full_name, role=user.role,
            must_change_password=user.must_change_password,
        ),
        csrf_token=result.session.csrf_token,
        session_ref=result.session.session_ref,
    )


@router.post("/login")
def login(
    request: Request,
    response: Response,
    data: LoginRequest = Depends(json_body(LoginRequest, after=login_gate)),
) -> SignedInOut:
    state = request.app.state
    result = service.login(
        state.db, state.passwords, data.email, data.password, presented_token(request)
    )
    return _signed_in(request, response, result)


@router.get("/demo-accounts")
def demo_accounts(request: Request) -> DemoAccountsOut:
    """Empty unless quick sign-in is on."""
    if not request.app.state.settings.demo_quick_login:
        return DemoAccountsOut(accounts=[])
    return DemoAccountsOut(accounts=[
        DemoAccountOut(role=role, full_name=QUICK_ACCOUNTS[role].full_name)
        for role in ("admin", "it_support", "employee")
    ])


def quick_login_gate(request: Request) -> None:
    """Off: there is no such thing. On: the same Origin check and limit as a password sign-in."""
    if not request.app.state.settings.demo_quick_login:
        raise ApiError(404, "NOT_FOUND", "Not Found")
    require_origin(request)
    login_gate(request, None)


@router.post("/demo-login")
def demo_login(
    request: Request,
    response: Response,
    data: DemoLoginRequest = Depends(json_body(DemoLoginRequest, after=quick_login_gate)),
) -> SignedInOut:
    account = QUICK_ACCOUNTS[data.role]
    result = service.demo_login(
        request.app.state.db, account.email, account.role, presented_token(request)
    )
    return _signed_in(request, response, result)


@router.post("/logout", status_code=204)
def logout(request: Request, identity: Identity = Depends(logout_identity)) -> Response:
    service.logout(request.app.state.db, identity, request.headers.get(CSRF_HEADER, ""))
    response = Response(status_code=204)
    clear_cookie(request, response)
    return response


@router.get("/me")
def me(identity: Identity = Depends(bootstrap_identity)) -> SignedInOut:
    return SignedInOut(
        user=UserOut(
            id=identity.user_id, email=identity.email, full_name=identity.full_name,
            role=identity.role, must_change_password=identity.must_change_password,
        ),
        csrf_token=identity.csrf_token,
        session_ref=identity.session_ref,
    )


@router.post("/change-password")
def change_password(
    request: Request,
    response: Response,
    data: ChangePasswordRequest = Depends(json_body(ChangePasswordRequest, after=verified_identity)),
    identity: Identity = Depends(verified_identity),
) -> SignedInOut:
    state = request.app.state
    result = service.change_password(
        state.db, state.passwords, state.limits, identity, data.current_password, data.new_password
    )
    return _signed_in(request, response, result)
