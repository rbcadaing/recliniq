"""Ports the audit services depend on. Infrastructure provides the implementations.

Creates, updates, soft deletes, and restores are captured by the database itself (see
``backend/README.md`` -> Audit trail), so there is no port for them. Views must be recorded
explicitly through ``AuditRecorder``.
"""

import uuid
from dataclasses import dataclass
from typing import Protocol

from app.domain.audit.entities import AuditEntry, AuditLogFilter


@dataclass(frozen=True)
class AuditLogPage:
    items: list[AuditEntry]
    has_more: bool


class AuditRecorder(Protocol):
    async def record_view(
        self,
        *,
        actor_id: uuid.UUID | None,
        entity_type: str,
        entity_id: uuid.UUID,
        subject_id: uuid.UUID | None,
    ) -> None:
        """Record that ``actor_id`` viewed a record. Commits or rolls back with the request."""
        ...


class AuditLogReader(Protocol):
    async def search(self, criteria: AuditLogFilter, *, limit: int, offset: int) -> AuditLogPage:
        """Matching entries, newest first."""
        ...


class AuditContext(Protocol):
    async def bind_actor(self, user_id: uuid.UUID) -> None:
        """Attribute the rest of the current transaction's changes to ``user_id``."""
        ...
