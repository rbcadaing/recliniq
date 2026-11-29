"""ORM model for the append-only audit log. Exempt from soft delete (never deleted at all).

Rows are written by the ``audit_row_change()`` trigger (creates, updates, soft deletes,
restores) and by ``SqlAuditRecorder`` (views). The database rejects UPDATE, DELETE, and
TRUNCATE on this table; see the audit trail migration.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, Index, Text, Uuid, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.audit.entities import AuditAction
from app.infrastructure.db.base import Base

_ACTIONS = ", ".join(repr(action.value) for action in AuditAction)


class AuditLogModel(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (
        CheckConstraint(f"action IN ({_ACTIONS})", name="action_valid"),
        Index("ix_audit_logs_occurred_at", text("occurred_at DESC")),
        Index("ix_audit_logs_actor_occurred", "actor_id", text("occurred_at DESC")),
        Index("ix_audit_logs_subject_occurred", "subject_id", text("occurred_at DESC")),
        Index(
            "ix_audit_logs_entity_occurred", "entity_type", "entity_id", text("occurred_at DESC")
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=text("gen_random_uuid()")
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()"), nullable=False
    )
    # No foreign keys: entries must outlive whatever they mention, and trigger inserts must
    # never fail on a constraint.
    actor_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    entity_type: Mapped[str] = mapped_column(Text, nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    subject_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    changes: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    request_id: Mapped[str | None] = mapped_column(Text, nullable=True)
