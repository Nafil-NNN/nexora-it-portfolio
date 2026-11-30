"""The dashboard endpoint: counts only, no ticket content."""

from dataclasses import asdict

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from app.auth.dependencies import ready_identity
from app.auth.sessions import Identity
from app.dashboard import service

router = APIRouter(prefix="/api/v1/dashboard", tags=["dashboard"])


class ByStatus(BaseModel):
    open: int
    in_progress: int
    resolved: int
    closed: int


class DashboardOut(BaseModel):
    by_status: ByStatus
    total: int
    unassigned: int | None = None  # left out of the response for everyone but administrators


@router.get("", response_model_exclude_none=True)
def dashboard(request: Request, identity: Identity = Depends(ready_identity)) -> DashboardOut:
    """Every signed-in role, each within its own scope. Takes no parameters."""
    return DashboardOut.model_validate(asdict(service.ticket_counts(request.app.state.db, identity)))
