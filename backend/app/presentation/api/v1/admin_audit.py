"""Admin search over the append-only audit log (US-00.3). Read-only: entries cannot be changed."""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.domain.audit.entities import AuditAction, AuditEntry, AuditLogFilter
from app.presentation.dependencies import ListAuditLogsDep
from app.presentation.schemas import ErrorEnvelope
from app.presentation.security import AdminUserDep

router = APIRouter(prefix="/admin/audit-logs", tags=["admin"])

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
# Offset paging scans the skipped rows, and the log only grows: deeper than this, narrow the
# filters (for example the date range) instead.
MAX_OFFSET = 10_000


class FieldChangeResponse(BaseModel):
    old: Any
    new: Any


class AuditEntryResponse(BaseModel):
    id: uuid.UUID
    occurred_at: datetime
    actor_id: uuid.UUID | None
    action: AuditAction
    entity_type: str
    entity_id: uuid.UUID
    subject_id: uuid.UUID | None
    changes: dict[str, FieldChangeResponse]
    request_id: str | None

    @classmethod
    def from_entry(cls, entry: AuditEntry) -> "AuditEntryResponse":
        return cls(
            id=entry.id,
            occurred_at=entry.occurred_at,
            actor_id=entry.actor_id,
            action=entry.action,
            entity_type=entry.entity_type,
            entity_id=entry.entity_id,
            subject_id=entry.subject_id,
            changes={
                name: FieldChangeResponse(old=change.old, new=change.new)
                for name, change in entry.changes.items()
            },
            request_id=entry.request_id,
        )


class AuditLogPageResponse(BaseModel):
    items: list[AuditEntryResponse]
    limit: int
    offset: int
    has_more: bool


@router.get(
    "",
    response_model=AuditLogPageResponse,
    summary="Search the audit log (admin only), newest first",
    responses={
        401: {"model": ErrorEnvelope, "description": "not_authenticated"},
        403: {"model": ErrorEnvelope, "description": "permission_denied"},
        422: {"model": ErrorEnvelope, "description": "validation_error"},
    },
)
async def list_audit_logs(
    _admin: AdminUserDep,
    list_logs: ListAuditLogsDep,
    actor_id: Annotated[uuid.UUID | None, Query(description="User who acted")] = None,
    subject_id: Annotated[
        uuid.UUID | None, Query(description="Patient or other user the data is about")
    ] = None,
    entity_type: Annotated[str | None, Query(max_length=63)] = None,
    action: AuditAction | None = None,
    occurred_from: Annotated[
        datetime | None, Query(description="Inclusive lower bound (timezone-aware)")
    ] = None,
    occurred_to: Annotated[
        datetime | None, Query(description="Exclusive upper bound (timezone-aware)")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0, le=MAX_OFFSET)] = 0,
) -> AuditLogPageResponse:
    criteria = AuditLogFilter(
        actor_id=actor_id,
        subject_id=subject_id,
        entity_type=entity_type,
        action=action,
        occurred_from=occurred_from,
        occurred_to=occurred_to,
    )
    page = await list_logs.execute(criteria, limit=limit, offset=offset)
    return AuditLogPageResponse(
        items=[AuditEntryResponse.from_entry(entry) for entry in page.items],
        limit=limit,
        offset=offset,
        has_more=page.has_more,
    )
