"""Audit log adapters against real PostgreSQL: recording views and searching the log."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.middleware import actor_id_ctx, request_id_ctx
from app.domain.audit.entities import AuditAction, AuditLogFilter
from app.infrastructure.audit.models import AuditLogModel
from app.infrastructure.audit.repositories import SqlAuditLogReader, SqlAuditRecorder
from tests.integration.audit_support import audit_rows

BASE = datetime(2030, 1, 1, tzinfo=UTC)  # after any entry other tests or migrations write


@pytest.fixture(autouse=True)
def reset_audit_context() -> Iterator[None]:
    request_token = request_id_ctx.set(None)
    actor_token = actor_id_ctx.set(None)
    yield
    actor_id_ctx.reset(actor_token)
    request_id_ctx.reset(request_token)


async def _entry(
    session: AsyncSession,
    *,
    minutes: int,
    actor_id: uuid.UUID | None = None,
    subject_id: uuid.UUID | None = None,
    entity_type: str = "patients",
    action: AuditAction = AuditAction.VIEW,
) -> AuditLogModel:
    model = AuditLogModel(
        occurred_at=BASE + timedelta(minutes=minutes),
        actor_id=actor_id,
        action=action.value,
        entity_type=entity_type,
        entity_id=uuid.uuid4(),
        subject_id=subject_id,
        changes={},
    )
    session.add(model)
    await session.flush()
    return model


def _in_window(**criteria: object) -> AuditLogFilter:
    return AuditLogFilter(occurred_from=BASE, **criteria)  # type: ignore[arg-type]


# --- Recording views --------------------------------------------------------------------


async def test_record_view_writes_a_view_entry(db_session: AsyncSession) -> None:
    request_id_ctx.set("req-view-1")
    viewer, patient, record = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    await SqlAuditRecorder(db_session).record_view(
        actor_id=viewer, entity_type="medical_records", entity_id=record, subject_id=patient
    )

    assert await audit_rows(db_session, record) == [
        {
            "actor_id": viewer,
            "action": "view",
            "entity_type": "medical_records",
            "entity_id": record,
            "subject_id": patient,
            "changes": {},
            "request_id": "req-view-1",
        }
    ]


async def test_view_entry_rolls_back_with_its_transaction(db_session: AsyncSession) -> None:
    record = uuid.uuid4()

    savepoint = await db_session.begin_nested()
    await SqlAuditRecorder(db_session).record_view(
        actor_id=None, entity_type="medical_records", entity_id=record, subject_id=None
    )
    await savepoint.rollback()

    assert await audit_rows(db_session, record) == []


# --- Searching --------------------------------------------------------------------------


async def test_filters_combine_with_and(db_session: AsyncSession) -> None:
    alice, bob, patient = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    match = await _entry(db_session, minutes=1, actor_id=alice, subject_id=patient)
    await _entry(db_session, minutes=2, actor_id=bob, subject_id=patient)
    await _entry(db_session, minutes=3, actor_id=alice, subject_id=uuid.uuid4())
    await _entry(
        db_session, minutes=4, actor_id=alice, subject_id=patient, action=AuditAction.UPDATE
    )
    await _entry(db_session, minutes=5, actor_id=alice, subject_id=patient, entity_type="users")
    reader = SqlAuditLogReader(db_session)

    page = await reader.search(
        _in_window(
            actor_id=alice, subject_id=patient, entity_type="patients", action=AuditAction.VIEW
        ),
        limit=50,
        offset=0,
    )

    assert [entry.id for entry in page.items] == [match.id]
    assert page.has_more is False


async def test_single_filters(db_session: AsyncSession) -> None:
    alice, patient = uuid.uuid4(), uuid.uuid4()
    by_alice = await _entry(db_session, minutes=1, actor_id=alice)
    about_patient = await _entry(db_session, minutes=2, subject_id=patient)
    reader = SqlAuditLogReader(db_session)

    by_actor = await reader.search(_in_window(actor_id=alice), limit=50, offset=0)
    by_subject = await reader.search(_in_window(subject_id=patient), limit=50, offset=0)

    assert [e.id for e in by_actor.items] == [by_alice.id]
    assert [e.id for e in by_subject.items] == [about_patient.id]


async def test_range_includes_start_and_excludes_end(db_session: AsyncSession) -> None:
    patient = uuid.uuid4()
    before = await _entry(db_session, minutes=9, subject_id=patient)
    at_start = await _entry(db_session, minutes=10, subject_id=patient)
    inside = await _entry(db_session, minutes=15, subject_id=patient)
    await _entry(db_session, minutes=20, subject_id=patient)  # at the end: excluded

    page = await SqlAuditLogReader(db_session).search(
        AuditLogFilter(
            subject_id=patient,
            occurred_from=BASE + timedelta(minutes=10),
            occurred_to=BASE + timedelta(minutes=20),
        ),
        limit=50,
        offset=0,
    )

    assert [e.id for e in page.items] == [inside.id, at_start.id]
    assert before.id not in {e.id for e in page.items}


async def test_pages_are_newest_first_without_overlap(db_session: AsyncSession) -> None:
    patient = uuid.uuid4()
    entries = [await _entry(db_session, minutes=m, subject_id=patient) for m in range(5)]
    newest_first = [e.id for e in reversed(entries)]
    reader = SqlAuditLogReader(db_session)
    criteria = _in_window(subject_id=patient)

    first = await reader.search(criteria, limit=2, offset=0)
    second = await reader.search(criteria, limit=2, offset=2)
    last = await reader.search(criteria, limit=2, offset=4)

    assert [e.id for e in first.items] == newest_first[:2]
    assert [e.id for e in second.items] == newest_first[2:4]
    assert [e.id for e in last.items] == newest_first[4:]
    assert (first.has_more, second.has_more, last.has_more) == (True, True, False)


async def test_entries_map_changes(db_session: AsyncSession) -> None:
    model = AuditLogModel(
        occurred_at=BASE,
        action="update",
        entity_type="users",
        entity_id=uuid.uuid4(),
        changes={"last_name": {"old": "Reyes", "new": "Santos"}},
    )
    db_session.add(model)
    await db_session.flush()

    page = await SqlAuditLogReader(db_session).search(
        _in_window(entity_type="users"), limit=50, offset=0
    )

    [entry] = [e for e in page.items if e.id == model.id]
    assert entry.action is AuditAction.UPDATE
    assert entry.changes["last_name"].old == "Reyes"
    assert entry.changes["last_name"].new == "Santos"
