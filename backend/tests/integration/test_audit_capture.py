"""Audit capture against real PostgreSQL: triggers, redaction, actor and request binding,
append-only enforcement, and the coverage guards."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.middleware import actor_id_ctx, request_id_ctx
from app.infrastructure.accounts.models import (
    DoctorProfileModel,
    RefreshTokenModel,
    SpecializationModel,
    UserModel,
)
from app.infrastructure.accounts.repositories import SqlUserRepository
from app.infrastructure.audit.context import SqlAuditContext
from app.infrastructure.db.migration_helpers import audit_sql, unaudit_sql
from app.infrastructure.db.models import Base
from app.infrastructure.db.soft_delete import SOFT_DELETE_EXEMPT_TABLES
from tests.integration.audit_support import add_user, audit_rows
from tests.soft_delete_models import WidgetBase

REDACTED = "[redacted]"
# Column names that suggest a secret. Audited columns matching this must be redacted.
SECRET_COLUMN = (
    r"(password|passcode|secret|token|_hash$|_key$|^key$|apikey|otp|_pin$|^pin$|salt|seed)"
)


@pytest.fixture(autouse=True)
def reset_audit_context() -> Iterator[None]:
    request_token = request_id_ctx.set(None)
    actor_token = actor_id_ctx.set(None)
    yield
    actor_id_ctx.reset(actor_token)
    request_id_ctx.reset(request_token)


# --- Creates and updates ----------------------------------------------------------------


async def test_create_records_every_column_and_redacts_secrets(db_session: AsyncSession) -> None:
    user = await add_user(db_session)

    [entry] = await audit_rows(db_session, user.id)

    assert entry["action"] == "create"
    assert entry["entity_type"] == "users"
    assert entry["subject_id"] == user.id
    assert entry["actor_id"] is None
    changes = entry["changes"]
    assert changes["password_hash"] == {"old": None, "new": REDACTED}
    assert changes["email"] == {"old": None, "new": user.email}
    assert changes["middle_name"] == {"old": None, "new": None}
    assert "created_at" not in changes
    assert "updated_at" not in changes
    assert "secret-hash" not in str(changes)


async def test_bulk_update_is_captured_with_only_changed_columns(db_session: AsyncSession) -> None:
    user = await add_user(db_session)
    verified_at = datetime(2026, 11, 29, 8, 0, tzinfo=UTC)

    await SqlUserRepository(db_session).mark_email_verified(user.id, verified_at)

    entry = (await audit_rows(db_session, user.id))[-1]
    assert entry["action"] == "update"
    assert list(entry["changes"]) == ["email_verified_at"]
    assert entry["changes"]["email_verified_at"]["old"] is None
    assert datetime.fromisoformat(entry["changes"]["email_verified_at"]["new"]) == verified_at


async def test_password_change_is_redacted(db_session: AsyncSession) -> None:
    user = await add_user(db_session)

    await SqlUserRepository(db_session).update_password(user.id, "$argon2id$new-secret")

    entry = (await audit_rows(db_session, user.id))[-1]
    assert entry["changes"] == {"password_hash": {"old": REDACTED, "new": REDACTED}}


async def test_update_that_changes_nothing_is_not_recorded(db_session: AsyncSession) -> None:
    user = await add_user(db_session)

    await db_session.execute(
        update(UserModel).where(UserModel.id == user.id).values(first_name=user.first_name)
    )
    await db_session.execute(
        text("UPDATE users SET updated_at = now() + interval '1 hour' WHERE id = :id"),
        {"id": user.id},
    )

    assert [e["action"] for e in await audit_rows(db_session, user.id)] == ["create"]


async def test_raw_sql_update_is_captured(db_session: AsyncSession) -> None:
    user = await add_user(db_session)

    await db_session.execute(
        text("UPDATE users SET last_name = 'Santos' WHERE id = :id"), {"id": user.id}
    )

    entry = (await audit_rows(db_session, user.id))[-1]
    assert entry["changes"] == {"last_name": {"old": "Reyes", "new": "Santos"}}


async def test_rolled_back_change_leaves_no_entry(db_session: AsyncSession) -> None:
    user_id = (await add_user(db_session)).id  # the rollback expires the ORM object

    savepoint = await db_session.begin_nested()
    await db_session.execute(
        update(UserModel).where(UserModel.id == user_id).values(last_name="Rolled Back")
    )
    await savepoint.rollback()

    assert [e["action"] for e in await audit_rows(db_session, user_id)] == ["create"]


# --- Soft delete and restore ------------------------------------------------------------


async def test_soft_delete_and_restore_are_distinguished(db_session: AsyncSession) -> None:
    repo = SqlUserRepository(db_session)
    user = await add_user(db_session)
    admin = await add_user(db_session, role="admin")

    await repo.soft_delete(user, admin.id)
    await repo.soft_delete(user, uuid.uuid4())  # already deleted: changes nothing
    await repo.restore(user)

    entries = await audit_rows(db_session, user.id)
    assert [e["action"] for e in entries] == ["create", "soft_delete", "restore"]
    deleted = entries[1]
    assert set(deleted["changes"]) == {"deleted_at", "deleted_by"}
    assert deleted["changes"]["deleted_by"] == {"old": None, "new": str(admin.id)}
    # No actor is bound here, so the trigger falls back to deleted_by.
    assert deleted["actor_id"] == admin.id


# --- Per-table configuration ------------------------------------------------------------


async def test_doctor_profile_uses_user_id_as_entity_and_subject(db_session: AsyncSession) -> None:
    user = await add_user(db_session)
    specialization = await db_session.scalar(select(SpecializationModel).limit(1))
    assert specialization is not None
    db_session.add(
        DoctorProfileModel(
            user_id=user.id, specialization_id=specialization.id, prc_license_no="7654321"
        )
    )
    await db_session.flush()

    [entry] = [e for e in await audit_rows(db_session, user.id) if e["entity_type"] != "users"]

    assert entry["entity_type"] == "doctor_profiles"
    assert entry["subject_id"] == user.id


async def test_refresh_token_hash_is_redacted(db_session: AsyncSession) -> None:
    user = await add_user(db_session)
    token = RefreshTokenModel(
        user_id=user.id,
        family_id=uuid.uuid4(),
        token_hash="a" * 64,
        expires_at=datetime.now(UTC) + timedelta(days=30),
    )
    db_session.add(token)
    await db_session.flush()

    [entry] = await audit_rows(db_session, token.id)

    assert entry["subject_id"] == user.id
    assert entry["changes"]["token_hash"] == {"old": None, "new": REDACTED}


# --- Actor and request binding ----------------------------------------------------------


async def test_request_id_is_bound_when_the_transaction_begins(db_session: AsyncSession) -> None:
    request_id_ctx.set("req-audit-1")

    user = await add_user(db_session)

    setting = await db_session.scalar(text("SELECT current_setting('recliniq.request_id', true)"))
    assert setting == "req-audit-1"
    [entry] = await audit_rows(db_session, user.id)
    assert entry["request_id"] == "req-audit-1"


async def test_bind_actor_attributes_later_changes(db_session: AsyncSession) -> None:
    actor = await add_user(db_session, role="admin")
    target = await add_user(db_session)

    await SqlAuditContext(db_session).bind_actor(actor.id)
    await db_session.execute(
        update(UserModel).where(UserModel.id == target.id).values(last_name="Cruz")
    )

    setting = await db_session.scalar(text("SELECT current_setting('recliniq.actor_id', true)"))
    assert setting == str(actor.id)
    assert actor_id_ctx.get() == actor.id
    entries = await audit_rows(db_session, target.id)
    assert [e["actor_id"] for e in entries] == [None, actor.id]


# --- Append-only ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_logs SET action = 'view' WHERE entity_id = :id",
        "DELETE FROM audit_logs WHERE entity_id = :id",  # hard-delete-ok: asserts it is rejected
        "TRUNCATE audit_logs",
    ],
)
async def test_audit_log_rejects_changes(db_session: AsyncSession, statement: str) -> None:
    user = await add_user(db_session)
    # The hard-delete maintenance override must not bypass the append-only guard.
    await db_session.execute(text("SET LOCAL recliniq.allow_hard_delete = 'on'"))

    with pytest.raises(DBAPIError, match="append-only"):
        async with db_session.begin_nested():
            await db_session.execute(text(statement), {"id": user.id})

    [entry] = await audit_rows(db_session, user.id)
    assert entry["action"] == "create"


# --- Coverage guards --------------------------------------------------------------------


async def audit_trigger_args(session: AsyncSession) -> dict[str, list[str]]:
    """Audited table -> its trigger arguments (id column, subject column, redacted columns)."""
    rows = await session.execute(
        text(
            "SELECT c.relname, t.tgargs FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
            "WHERE NOT t.tgisinternal AND t.tgname = c.relname || '_audit'"
        )
    )
    return {name: bytes(raw).decode().split("\x00")[:-1] for name, raw in rows}


async def unaudited_tables(session: AsyncSession, tables: list[str]) -> list[str]:
    return sorted(set(tables) - set(await audit_trigger_args(session)))


async def unredacted_secret_columns(session: AsyncSession) -> list[str]:
    triggers = await audit_trigger_args(session)
    rows = await session.execute(
        text(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND column_name ~ :pattern"
        ),
        {"pattern": SECRET_COLUMN},
    )
    return sorted(
        f"{table}.{column}"
        for table, column in rows
        if table in triggers and column not in triggers[table][2:]
    )


async def misconfigured_audit_columns(session: AsyncSession) -> list[str]:
    """Trigger id/subject columns that don't exist or aren't UUIDs (every write would fail)."""
    triggers = await audit_trigger_args(session)
    rows = await session.execute(
        text(
            "SELECT table_name, column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = current_schema()"
        )
    )
    types = {(table, column): data_type for table, column, data_type in rows}
    problems = []
    for table, args in sorted(triggers.items()):
        for role, column in (("id_column", args[0]), ("subject_column", args[1])):
            if role == "subject_column" and column == "":
                continue
            if types.get((table, column)) != "uuid":
                problems.append(f"{table}.{column} ({role})")
    return problems


async def test_every_soft_deletable_table_is_audited(db_session: AsyncSession) -> None:
    soft_deletable = [
        name
        for name, table in Base.metadata.tables.items()
        if "deleted_at" in table.c and name not in SOFT_DELETE_EXEMPT_TABLES
    ]
    missing = await unaudited_tables(db_session, soft_deletable)
    assert missing == [], f"call audit_table() in the migration for: {missing}"


async def test_every_secret_column_is_redacted(db_session: AsyncSession) -> None:
    unredacted = await unredacted_secret_columns(db_session)
    assert unredacted == [], f"pass these columns in audit_table(redact=...): {unredacted}"


async def test_every_audit_trigger_uses_uuid_key_columns(db_session: AsyncSession) -> None:
    problems = await misconfigured_audit_columns(db_session)
    assert problems == [], (
        f"audit_table() id_column/subject_column must be UUID columns: {problems}"
    )


async def test_misconfigured_key_column_is_detected(db_session: AsyncSession) -> None:
    await db_session.run_sync(lambda s: WidgetBase.metadata.create_all(s.connection()))
    await db_session.execute(text(audit_sql("test_widgets", subject_column="code")))
    await db_session.execute(text(audit_sql("test_widget_parts", id_column="part_id")))

    assert await misconfigured_audit_columns(db_session) == [
        "test_widget_parts.part_id (id_column)",
        "test_widgets.code (subject_column)",
    ]


async def test_unaudited_table_is_detected(db_session: AsyncSession) -> None:
    await db_session.run_sync(lambda s: WidgetBase.metadata.create_all(s.connection()))
    assert await unaudited_tables(db_session, ["test_widgets"]) == ["test_widgets"]

    await db_session.execute(text(audit_sql("test_widgets")))
    assert await unaudited_tables(db_session, ["test_widgets"]) == []


@pytest.mark.parametrize(
    "column", ["api_key_hash", "api_key", "totp_seed", "otp_code", "reset_token", "pin"]
)
async def test_unredacted_secret_column_is_detected(db_session: AsyncSession, column: str) -> None:
    await db_session.run_sync(lambda s: WidgetBase.metadata.create_all(s.connection()))
    await db_session.execute(text(f"ALTER TABLE test_widgets ADD COLUMN {column} text"))
    await db_session.execute(text(audit_sql("test_widgets")))
    assert await unredacted_secret_columns(db_session) == [f"test_widgets.{column}"]

    await db_session.execute(text(unaudit_sql("test_widgets")))
    await db_session.execute(text(audit_sql("test_widgets", redact=(column,))))
    assert await unredacted_secret_columns(db_session) == []
