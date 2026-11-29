"""Helpers for the audit trail integration tests."""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.accounts.models import UserModel


def new_user(**overrides: Any) -> UserModel:
    suffix = uuid.uuid4().hex[:8]
    values: dict[str, Any] = {
        "email": f"user-{suffix}@example.com",
        "mobile": f"+6391{int(suffix, 16) % 10**8:08d}",
        "password_hash": "$argon2id$secret-hash",
        "first_name": "Ana",
        "last_name": "Reyes",
        "role": "doctor",
        "privacy_consent_at": datetime.now(UTC),
        "privacy_notice_version": "2026-11",
    }
    values.update(overrides)
    return UserModel(**values)


async def add_user(session: AsyncSession, **overrides: Any) -> UserModel:
    user = new_user(**overrides)
    session.add(user)
    await session.flush()
    return user


async def audit_rows(session: AsyncSession, entity_id: uuid.UUID) -> list[dict[str, Any]]:
    """Entries for ``entity_id``, oldest first, as plain dicts."""
    result = await session.execute(
        text(
            "SELECT actor_id, action, entity_type, entity_id, subject_id, changes, request_id "
            "FROM audit_logs WHERE entity_id = :id ORDER BY occurred_at, id"
        ),
        {"id": entity_id},
    )
    return [dict(row._mapping) for row in result]
