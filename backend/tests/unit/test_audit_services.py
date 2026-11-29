"""Audit services with an in-memory reader."""

import uuid
from datetime import UTC, datetime

from app.application.audit.ports import AuditLogPage
from app.application.audit.services import ListAuditLogs
from app.domain.audit.entities import AuditAction, AuditEntry, AuditLogFilter

ENTRY = AuditEntry(
    id=uuid.uuid4(),
    occurred_at=datetime(2026, 11, 29, tzinfo=UTC),
    actor_id=None,
    action=AuditAction.CREATE,
    entity_type="users",
    entity_id=uuid.uuid4(),
    subject_id=None,
)


class FakeReader:
    def __init__(self) -> None:
        self.calls: list[tuple[AuditLogFilter, int, int]] = []

    async def search(self, criteria: AuditLogFilter, *, limit: int, offset: int) -> AuditLogPage:
        self.calls.append((criteria, limit, offset))
        return AuditLogPage(items=[ENTRY], has_more=True)


async def test_list_passes_criteria_and_paging_through() -> None:
    reader = FakeReader()
    criteria = AuditLogFilter(subject_id=uuid.uuid4(), action=AuditAction.VIEW)

    page = await ListAuditLogs(reader).execute(criteria, limit=10, offset=20)

    assert reader.calls == [(criteria, 10, 20)]
    assert page == AuditLogPage(items=[ENTRY], has_more=True)
