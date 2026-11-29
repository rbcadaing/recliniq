"""Audit trail entities. Pure Python: what an audit entry is and how the log can be searched."""

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from app.domain.errors import DomainValidationError


class AuditAction(StrEnum):
    CREATE = "create"
    UPDATE = "update"
    SOFT_DELETE = "soft_delete"
    RESTORE = "restore"
    VIEW = "view"


@dataclass(frozen=True)
class FieldChange:
    old: Any
    new: Any


@dataclass(frozen=True)
class AuditEntry:
    """One immutable audit record. ``actor_id`` is ``None`` for anonymous and system actions."""

    id: uuid.UUID
    occurred_at: datetime
    actor_id: uuid.UUID | None
    action: AuditAction
    entity_type: str
    entity_id: uuid.UUID
    subject_id: uuid.UUID | None
    changes: dict[str, FieldChange] = field(default_factory=dict)
    request_id: str | None = None


@dataclass(frozen=True)
class AuditLogFilter:
    """Search criteria, combined with AND. The time range is ``[occurred_from, occurred_to)``."""

    actor_id: uuid.UUID | None = None
    subject_id: uuid.UUID | None = None
    entity_type: str | None = None
    action: AuditAction | None = None
    occurred_from: datetime | None = None
    occurred_to: datetime | None = None

    def __post_init__(self) -> None:
        for name in ("occurred_from", "occurred_to"):
            bound: datetime | None = getattr(self, name)
            if bound is not None and bound.utcoffset() is None:
                raise DomainValidationError(
                    "Timestamps must include a time zone.",
                    details=[{"field": name, "message": "must include a time zone"}],
                )
        if (
            self.occurred_from is not None
            and self.occurred_to is not None
            and self.occurred_from >= self.occurred_to
        ):
            raise DomainValidationError(
                "occurred_from must be before occurred_to.",
                details=[{"field": "occurred_from", "message": "must be before occurred_to"}],
            )
