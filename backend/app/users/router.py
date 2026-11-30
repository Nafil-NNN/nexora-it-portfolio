"""Administrator endpoints under /users.

Checks run in a fixed order: Origin, session, CSRF, password gate, role,
whether the account exists, then input, then business rules.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.auth.dependencies import json_body, ready_identity, ready_verified_identity
from app.auth.sessions import Identity
from app.errors import ApiError, forbidden
from app.users import rules, service

router = APIRouter(prefix="/api/v1/users", tags=["users"])

Role = Literal["employee", "it_support", "admin"]
UserId = Annotated[int, Path(ge=1, le=2**63 - 1)]


def admin_reader(identity: Identity = Depends(ready_identity)) -> Identity:
    if identity.role != "admin":
        raise forbidden()
    return identity


def admin_writer(identity: Identity = Depends(ready_verified_identity)) -> Identity:
    if identity.role != "admin":
        raise forbidden()
    return identity


def existing_target(request: Request, user_id: UserId, identity: Identity = Depends(admin_writer)) -> Identity:
    """404 for an unknown account before the body is looked at. Accounts are never deleted."""
    service.get_user(request.app.state.db, user_id)
    return identity


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class CreateUserRequest(_Strict):
    email: Annotated[str, Field(max_length=254)]
    full_name: Annotated[str, Field(max_length=200)]
    role: Role
    temporary_password: str  # its rules are checked by the service, with field messages

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        return rules.email(value)

    @field_validator("full_name")
    @classmethod
    def _full_name(cls, value: str) -> str:
        return rules.full_name(value)


class UpdateUserRequest(_Strict):
    full_name: Annotated[str, Field(max_length=200)] | None = None
    role: Role | None = None
    is_active: bool | None = None
    temporary_password: str | None = None

    @field_validator("full_name")
    @classmethod
    def _full_name(cls, value: str | None) -> str | None:
        return None if value is None else rules.full_name(value)

    @model_validator(mode="after")
    def _something_without_nulls(self):
        if not self.model_fields_set:
            raise ValueError("Send at least one field")
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("Fields must not be null")
        return self


class ResetPasswordRequest(_Strict):
    temporary_password: str


class ListQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    role: Role | None = None
    is_active: Literal["true", "false"] | None = None
    page: Annotated[int, Field(ge=1, le=1_000_000)] = 1
    page_size: Annotated[int, Field(ge=1, le=100)] = 20


class UserOut(BaseModel):
    """Everything an administrator is told about an account. No hash, lockout or session data."""

    id: int
    email: str
    full_name: str
    role: str
    is_active: bool
    must_change_password: bool


class UserPage(BaseModel):
    items: list[UserOut]
    page: int
    page_size: int
    total: int


def _out(user) -> UserOut:
    return UserOut(
        id=user.id, email=user.email, full_name=user.full_name, role=user.role,
        is_active=user.is_active, must_change_password=user.must_change_password,
    )


def list_query(request: Request, _admin: Identity = Depends(admin_reader)) -> ListQuery:
    names = [name for name, _ in request.query_params.multi_items()]
    if len(names) != len(set(names)):
        raise ApiError(422, "VALIDATION_ERROR", "Request is invalid",
                       [{"field": "query", "message": "Give each parameter once"}])
    try:
        return ListQuery.model_validate(dict(request.query_params))
    except ValidationError as error:
        details = [
            {"field": ".".join(str(p) for p in e["loc"])[:100], "message": e["msg"]}
            for e in error.errors(include_input=False, include_url=False, include_context=False)
        ]
        raise ApiError(422, "VALIDATION_ERROR", "Request is invalid", details[:20]) from None


@router.get("")
def list_users(request: Request, query: ListQuery = Depends(list_query)) -> UserPage:
    users, total = service.list_users(
        request.app.state.db,
        role=query.role,
        is_active=None if query.is_active is None else query.is_active == "true",
        page=query.page,
        page_size=query.page_size,
    )
    return UserPage(
        items=[_out(u) for u in users], page=query.page, page_size=query.page_size, total=total
    )


@router.get("/{user_id}")
def get_user(request: Request, user_id: UserId, _admin: Identity = Depends(admin_reader)) -> UserOut:
    return _out(service.get_user(request.app.state.db, user_id))


@router.post("", status_code=201)
def create_user(
    request: Request,
    data: CreateUserRequest = Depends(json_body(CreateUserRequest, after=admin_writer)),
    identity: Identity = Depends(admin_writer),
) -> UserOut:
    state = request.app.state
    user = service.create_user(
        state.db, state.passwords, identity, email=data.email, full_name=data.full_name,
        role=data.role, temporary_password=data.temporary_password,
    )
    # Success is recorded only here, after the transaction has committed.
    state.audit.record("user.create", "success", actor_id=identity.user_id, target_id=user.id)
    return _out(user)


@router.patch("/{user_id}")
def update_user(
    request: Request,
    user_id: UserId,
    data: UpdateUserRequest = Depends(json_body(UpdateUserRequest, after=existing_target)),
    identity: Identity = Depends(admin_writer),
) -> UserOut:
    state = request.app.state
    changes = service.Changes(**data.model_dump(exclude_unset=True))
    user, actions = service.update_user(state.db, state.passwords, identity, user_id, changes)
    for action in actions or ("user.update",):
        state.audit.record(
            action, "success" if actions else "unchanged",
            actor_id=identity.user_id, target_id=user_id,
        )
    return _out(user)


@router.post("/{user_id}/reset-password", status_code=204)
def reset_password(
    request: Request,
    user_id: UserId,
    data: ResetPasswordRequest = Depends(json_body(ResetPasswordRequest, after=existing_target)),
    identity: Identity = Depends(admin_writer),
) -> Response:
    state = request.app.state
    service.reset_password(state.db, state.passwords, identity, user_id, data.temporary_password)
    state.audit.record(
        "user.password_reset", "success", actor_id=identity.user_id, target_id=user_id
    )
    return Response(status_code=204)
