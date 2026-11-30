"""Ticket endpoints. There is no editing of title, description or priority, and no history view.

Checks run in a fixed order: Origin, session, CSRF, password gate, role,
whether the ticket is visible, then input, version and business rules.
"""

import unicodedata
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_serializer, field_validator

from app.auth.dependencies import json_body, ready_identity, ready_verified_identity
from app.auth.sessions import Identity
from app.errors import ApiError, forbidden
from app.tickets import service

router = APIRouter(prefix="/api/v1/tickets", tags=["tickets"])

Priority = Literal["low", "medium", "high", "urgent"]
Status = Literal["open", "in_progress", "resolved", "closed"]
TicketId = Annotated[int, Path(ge=1, le=2**63 - 1)]
Version = Annotated[int, Field(ge=1, le=2**31 - 1)]

# A 5000-character description can take 60 KB as escaped JSON.
CREATE_MAX_BYTES = 64 * 1024

# Bidirectional overrides and isolates can make a title read differently from what it holds.
TITLE_BIDI = "\u202d\u202e\u2066\u2067\u2068\u2069"
# Unicode general categories: letter, number, punctuation and symbol (which includes emoji).
VISIBLE = ("L", "N", "P", "S")


def _text(value: str, minimum: int, maximum: int, *, lines: bool) -> str:
    """Trim, check the length in characters, refuse control characters and require some text.

    `lines` is False only for titles, which are one line and may not reorder their own text.
    """
    cleaned = value.strip()
    if not minimum <= len(cleaned) <= maximum:
        raise ValueError(f"Must be {minimum}-{maximum} characters")
    allowed = "\n\r\t" if lines else ""
    # Titles also refuse the Unicode line and paragraph separators.
    separators = "" if lines else "\u2028\u2029" + TITLE_BIDI
    if any(
        ((ord(c) < 32 or 127 <= ord(c) < 160) and c not in allowed) or c in separators for c in cleaned
    ):
        raise ValueError("Contains characters that are not allowed")
    if not any(unicodedata.category(c).startswith(VISIBLE) for c in cleaned):
        raise ValueError("Must contain a letter, number, punctuation mark or symbol")
    return cleaned


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class CreateTicketRequest(_Strict):
    title: str
    description: str
    priority: Priority

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        return _text(value, 5, 150, lines=False)

    @field_validator("description")
    @classmethod
    def _description(cls, value: str) -> str:
        return _text(value, 10, 5000, lines=True)


class AssignRequest(_Strict):
    assignee_id: Annotated[int, Field(ge=1, le=2**63 - 1)] | None  # required; null unassigns
    version: Version


class StatusRequest(_Strict):
    status: Status
    version: Version
    note: str | None = None

    @field_validator("note")
    @classmethod
    def _note(cls, value: str | None) -> str | None:
        return None if value is None else _text(value, 1, 500, lines=True)


class ListQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    status: Status | None = None
    priority: Priority | None = None
    page: Annotated[int, Field(ge=1, le=1_000_000)] = 1
    page_size: Annotated[int, Field(ge=1, le=100)] = 20


class PersonOut(BaseModel):
    id: int
    full_name: str


class TicketOut(BaseModel):
    id: int
    title: str
    description: str
    priority: str
    status: str
    requester: PersonOut
    assignee: PersonOut | None
    version: int
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None
    closed_at: datetime | None

    @field_serializer("created_at", "updated_at", "resolved_at", "closed_at")
    def _utc(self, value: datetime | None) -> str | None:
        return None if value is None else value.astimezone(UTC).isoformat().replace("+00:00", "Z")


class TicketPage(BaseModel):
    items: list[TicketOut]
    page: int
    page_size: int
    total: int


def _out(view: service.TicketView) -> TicketOut:
    return TicketOut.model_validate(asdict(view))


# Who may use each endpoint at all. Which tickets they see is decided in the service.


def employee_writer(identity: Identity = Depends(ready_verified_identity)) -> Identity:
    if identity.role != "employee":
        raise forbidden()
    return identity


def admin_writer(identity: Identity = Depends(ready_verified_identity)) -> Identity:
    if identity.role != "admin":
        raise forbidden()
    return identity


def staff_writer(identity: Identity = Depends(ready_verified_identity)) -> Identity:
    if identity.role not in ("it_support", "admin"):
        raise forbidden()
    return identity


def _visible(request: Request, identity: Identity, ticket_id: int) -> Identity:
    """404 for a ticket outside the user's scope before the body is looked at."""
    service.get_ticket(request.app.state.db, identity, ticket_id)
    return identity


def assignable(request: Request, ticket_id: TicketId, identity: Identity = Depends(admin_writer)) -> Identity:
    return _visible(request, identity, ticket_id)


def changeable(request: Request, ticket_id: TicketId, identity: Identity = Depends(staff_writer)) -> Identity:
    return _visible(request, identity, ticket_id)


def list_query(request: Request, _identity: Identity = Depends(ready_identity)) -> ListQuery:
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
def list_tickets(
    request: Request,
    query: ListQuery = Depends(list_query),
    identity: Identity = Depends(ready_identity),
) -> TicketPage:
    items, total = service.list_tickets(
        request.app.state.db, identity, status=query.status, priority=query.priority,
        page=query.page, page_size=query.page_size,
    )
    return TicketPage(
        items=[_out(t) for t in items], page=query.page, page_size=query.page_size, total=total
    )


@router.post("", status_code=201)
def create_ticket(
    request: Request,
    data: CreateTicketRequest = Depends(
        json_body(CreateTicketRequest, after=employee_writer, max_bytes=CREATE_MAX_BYTES)
    ),
    identity: Identity = Depends(employee_writer),
) -> TicketOut:
    # Counted before creating, so parallel requests cannot pass the limit. Only tickets that
    # were created stay counted.
    quota = request.app.state.limits.tickets
    stamp = quota.acquire(identity.user_id)
    try:
        view = service.create_ticket(
            request.app.state.db, identity, title=data.title, description=data.description,
            priority=data.priority,
        )
    except BaseException:
        quota.release(identity.user_id, stamp)
        raise
    return _out(view)


@router.get("/{ticket_id}")
def get_ticket(
    request: Request, ticket_id: TicketId, identity: Identity = Depends(ready_identity)
) -> TicketOut:
    return _out(service.get_ticket(request.app.state.db, identity, ticket_id))


@router.put("/{ticket_id}/assignee")
def assign_ticket(
    request: Request,
    ticket_id: TicketId,
    data: AssignRequest = Depends(json_body(AssignRequest, after=assignable)),
    identity: Identity = Depends(admin_writer),
) -> TicketOut:
    return _out(service.assign_ticket(
        request.app.state.db, identity, ticket_id,
        assignee_id=data.assignee_id, version=data.version,
    ))


@router.post("/{ticket_id}/status")
def change_status(
    request: Request,
    ticket_id: TicketId,
    data: StatusRequest = Depends(json_body(StatusRequest, after=changeable)),
    identity: Identity = Depends(staff_writer),
) -> TicketOut:
    return _out(service.change_status(
        request.app.state.db, identity, ticket_id,
        status=data.status, version=data.version, note=data.note,
    ))
