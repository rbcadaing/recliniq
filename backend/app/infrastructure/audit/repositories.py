"""Audit log adapters: recording views and searching the log."""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.audit.ports import AuditLogPage
from app.core.middleware import request_id_ctx
from app.domain.audit.entities import AuditAction, AuditEntry, AuditLogFilter, FieldChange
from app.infrastructure.audit.models import AuditLogModel


def _to_entry(model: AuditLogModel) -> AuditEntry:
    changes: dict[str, Any] = model.changes
    return AuditEntry(
        id=model.id,
        occurred_at=model.occurred_at,
        actor_id=model.actor_id,
        action=AuditAction(model.action),
        entity_type=model.entity_type,
        entity_id=model.entity_id,
        subject_id=model.subject_id,
        changes={name: FieldChange(old=c["old"], new=c["new"]) for name, c in changes.items()},
        request_id=model.request_id,
    )


class SqlAuditRecorder:
    """Implements ``AuditRecorder``. Writes into the request's unit of work."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record_view(
        self,
        *,
        actor_id: uuid.UUID | None,
        entity_type: str,
        entity_id: uuid.UUID,
        subject_id: uuid.UUID | None,
    ) -> None:
        self._session.add(
            AuditLogModel(
                actor_id=actor_id,
                action=AuditAction.VIEW.value,
                entity_type=entity_type,
                entity_id=entity_id,
                subject_id=subject_id,
                changes={},
                request_id=request_id_ctx.get(),
            )
        )
        await self._session.flush()


class SqlAuditLogReader:
    """Implements ``AuditLogReader``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def search(self, criteria: AuditLogFilter, *, limit: int, offset: int) -> AuditLogPage:
        statement = select(AuditLogModel)
        if criteria.actor_id is not None:
            statement = statement.where(AuditLogModel.actor_id == criteria.actor_id)
        if criteria.subject_id is not None:
            statement = statement.where(AuditLogModel.subject_id == criteria.subject_id)
        if criteria.entity_type is not None:
            statement = statement.where(AuditLogModel.entity_type == criteria.entity_type)
        if criteria.action is not None:
            statement = statement.where(AuditLogModel.action == criteria.action.value)
        if criteria.occurred_from is not None:
            statement = statement.where(AuditLogModel.occurred_at >= criteria.occurred_from)
        if criteria.occurred_to is not None:
            statement = statement.where(AuditLogModel.occurred_at < criteria.occurred_to)
        statement = (
            statement.order_by(AuditLogModel.occurred_at.desc(), AuditLogModel.id.desc())
            .limit(limit + 1)
            .offset(offset)
        )
        rows = list(await self._session.scalars(statement))
        return AuditLogPage(
            items=[_to_entry(row) for row in rows[:limit]], has_more=len(rows) > limit
        )
