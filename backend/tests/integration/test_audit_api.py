"""Admin audit log endpoint and end-to-end attribution through the HTTP API (real PostgreSQL)."""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.accounts.mailer import InMemoryMailer
from app.infrastructure.accounts.models import UserModel
from app.presentation.dependencies import SessionDep
from app.presentation.security import CurrentUserDep
from tests.integration.api_support import CONFIRM, PASSWORD, SIGNUP, token_from, user_row
from tests.integration.audit_support import audit_rows

AUDIT = "/api/v1/admin/audit-logs"
LOGIN = "/api/v1/auth/login"
ADMIN_EMAIL = "ana.admin@example.com"
DOCTOR_EMAIL = "juan.delacruz@example.com"


async def _signed_in(
    client: AsyncClient,
    signup: Callable[..., dict[str, Any]],
    mailer: InMemoryMailer,
    **overrides: Any,
) -> str:
    assert (await client.post(SIGNUP, json=signup(**overrides))).status_code == 202
    assert (await client.post(CONFIRM, json={"token": token_from(mailer)})).status_code == 200
    email = overrides.get("email", DOCTOR_EMAIL).lower()
    response = await client.post(LOGIN, json={"email": email, "password": PASSWORD})
    assert response.status_code == 200
    token: str = response.json()["access_token"]
    return token


@pytest.fixture
async def doctor_token(
    client: AsyncClient, signup: Callable[..., dict[str, Any]], mailer: InMemoryMailer
) -> str:
    return await _signed_in(client, signup, mailer)


@pytest.fixture
async def admin(
    client: AsyncClient,
    signup: Callable[..., dict[str, Any]],
    mailer: InMemoryMailer,
    db_session: AsyncSession,
) -> tuple[uuid.UUID, str]:
    token = await _signed_in(
        client,
        signup,
        mailer,
        email=ADMIN_EMAIL,
        mobile="0918 765 4321",
        prc_license_no="54321",
    )
    row = await user_row(db_session, ADMIN_EMAIL)
    await db_session.execute(update(UserModel).where(UserModel.id == row.id).values(role="admin"))
    return row.id, token


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _iso(moment: datetime) -> str:
    return moment.isoformat()


# --- Access control ---------------------------------------------------------------------


async def test_requires_authentication(client: AsyncClient) -> None:
    response = await client.get(AUDIT)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"


async def test_non_admin_is_forbidden(client: AsyncClient, doctor_token: str) -> None:
    response = await client.get(AUDIT, headers=_auth(doctor_token))

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "permission_denied"
    assert "items" not in response.json()


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
async def test_entries_cannot_be_changed_through_the_api(
    client: AsyncClient, admin: tuple[uuid.UUID, str], method: str
) -> None:
    _, token = admin

    response = await client.request(method, AUDIT, headers=_auth(token))

    assert response.status_code == 405


# --- Filtering --------------------------------------------------------------------------


async def test_filter_by_subject_and_date_range(
    client: AsyncClient, admin: tuple[uuid.UUID, str], doctor_token: str
) -> None:
    admin_id, token = admin
    now = datetime.now(UTC)

    response = await client.get(
        AUDIT,
        headers=_auth(token),
        params={
            "subject_id": str(admin_id),
            "occurred_from": _iso(now - timedelta(minutes=5)),
            "occurred_to": _iso(now + timedelta(minutes=5)),
        },
    )

    assert response.status_code == 200
    body = response.json()
    items = body["items"]
    assert items
    assert {item["subject_id"] for item in items} == {str(admin_id)}
    times = [item["occurred_at"] for item in items]
    assert times == sorted(times, reverse=True)
    actions = {(item["entity_type"], item["action"]) for item in items}
    assert ("users", "create") in actions
    assert ("doctor_profiles", "create") in actions
    user_created = next(i for i in items if (i["entity_type"], i["action"]) == ("users", "create"))
    assert user_created["changes"]["password_hash"] == {"old": None, "new": "[redacted]"}
    assert body["limit"] == 50
    assert body["offset"] == 0

    outside = await client.get(
        AUDIT,
        headers=_auth(token),
        params={"subject_id": str(admin_id), "occurred_to": _iso(now - timedelta(hours=1))},
    )
    assert outside.json()["items"] == []


async def test_pagination_reports_more(client: AsyncClient, admin: tuple[uuid.UUID, str]) -> None:
    admin_id, token = admin
    params = {"subject_id": str(admin_id), "limit": 1}

    first = (await client.get(AUDIT, headers=_auth(token), params=params)).json()
    second = (await client.get(AUDIT, headers=_auth(token), params={**params, "offset": 1})).json()

    assert first["has_more"] is True
    assert len(first["items"]) == 1
    assert first["items"][0]["id"] != second["items"][0]["id"]


@pytest.mark.parametrize(
    ("params", "field"),
    [
        (
            {"occurred_from": "2026-11-29T10:00:00+00:00", "occurred_to": "2026-11-29T10:00:00Z"},
            "occurred_from",
        ),
        ({"occurred_from": "2026-11-29T10:00:00"}, "occurred_from"),
        ({"limit": 201}, "limit"),
        ({"offset": -1}, "offset"),
        ({"offset": 10_001}, "offset"),
        ({"action": "erase"}, "action"),
    ],
)
async def test_invalid_filters_are_rejected(
    client: AsyncClient, admin: tuple[uuid.UUID, str], params: dict[str, Any], field: str
) -> None:
    _, token = admin

    response = await client.get(AUDIT, headers=_auth(token), params=params)

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert field in {d["field"].split(".")[-1] for d in error["details"]}


# --- End-to-end attribution -------------------------------------------------------------


async def test_authenticated_change_records_actor_and_request_id(
    integration_app: FastAPI,
    client: AsyncClient,
    admin: tuple[uuid.UUID, str],
    db_session: AsyncSession,
) -> None:
    admin_id, token = admin
    target = await user_row(db_session, ADMIN_EMAIL)

    @integration_app.post("/api/v1/_test/rename")
    async def rename(user: CurrentUserDep, session: SessionDep) -> dict[str, str]:
        await session.execute(
            update(UserModel).where(UserModel.id == user.id).values(last_name="Audited")
        )
        return {}

    response = await client.post("/api/v1/_test/rename", headers=_auth(token))
    assert response.status_code == 200

    entries = await client.get(
        AUDIT,
        headers=_auth(token),
        params={"actor_id": str(admin_id), "entity_type": "users", "action": "update"},
    )
    # The admin's earlier email verification is attributed to them too; pick this request's.
    [entry] = [
        item
        for item in entries.json()["items"]
        if item["request_id"] == response.headers["X-Request-ID"]
    ]
    assert entry["entity_id"] == str(target.id)
    assert entry["changes"] == {"last_name": {"old": "Dela Cruz", "new": "Audited"}}
    assert entry["request_id"] == response.headers["X-Request-ID"]
    stored = await db_session.scalar(
        text("SELECT count(*) FROM audit_logs WHERE request_id = :rid"),
        {"rid": response.headers["X-Request-ID"]},
    )
    assert stored == 1


async def test_anonymous_request_after_authenticated_one_has_no_actor(
    client: AsyncClient,
    admin: tuple[uuid.UUID, str],
    signup: Callable[..., dict[str, Any]],
    db_session: AsyncSession,
) -> None:
    _, token = admin
    assert (await client.get(AUDIT, headers=_auth(token))).status_code == 200  # binds the admin

    response = await client.post(
        SIGNUP,
        json=signup(email="new.doc@example.com", mobile="0919 111 2222", prc_license_no="11111"),
    )

    assert response.status_code == 202
    new_user = await user_row(db_session, "new.doc@example.com")
    created = (await audit_rows(db_session, new_user.id))[0]
    assert created["action"] == "create"
    assert created["actor_id"] is None
    assert created["request_id"] == response.headers["X-Request-ID"]


async def test_sign_in_flows_attribute_changes_to_the_user(
    client: AsyncClient, doctor_token: str, db_session: AsyncSession
) -> None:
    doctor = await user_row(db_session, DOCTOR_EMAIL)
    entries = await db_session.execute(
        text(
            "SELECT entity_type, action, actor_id FROM audit_logs "
            "WHERE subject_id = :id ORDER BY occurred_at, id"
        ),
        {"id": doctor.id},
    )
    actors = {(row.entity_type, row.action): row.actor_id for row in entries}

    assert actors[("users", "create")] is None  # anonymous sign-up
    assert actors[("users", "update")] == doctor.id  # the emailed link proved the user
    assert actors[("refresh_tokens", "create")] == doctor.id  # the password proved the user
