"""Audit domain: search filter validation."""

from datetime import UTC, datetime, timedelta

import pytest

from app.domain.audit.entities import AuditAction, AuditLogFilter
from app.domain.errors import DomainValidationError

START = datetime(2026, 11, 1, tzinfo=UTC)


def test_empty_filter_is_valid() -> None:
    assert AuditLogFilter() == AuditLogFilter()


def test_valid_range() -> None:
    criteria = AuditLogFilter(occurred_from=START, occurred_to=START + timedelta(days=1))
    assert criteria.occurred_to == START + timedelta(days=1)


@pytest.mark.parametrize("field", ["occurred_from", "occurred_to"])
def test_naive_timestamp_is_rejected(field: str) -> None:
    with pytest.raises(DomainValidationError) as caught:
        AuditLogFilter(**{field: datetime(2026, 11, 1)})
    assert caught.value.details == [{"field": field, "message": "must include a time zone"}]


@pytest.mark.parametrize("delta", [timedelta(0), timedelta(hours=-1)])
def test_range_must_be_increasing(delta: timedelta) -> None:
    with pytest.raises(DomainValidationError) as caught:
        AuditLogFilter(occurred_from=START, occurred_to=START + delta)
    assert caught.value.details[0]["field"] == "occurred_from"


def test_open_ended_range_is_valid() -> None:
    assert AuditLogFilter(occurred_from=START).occurred_to is None
    assert AuditLogFilter(occurred_to=START, action=AuditAction.VIEW).action is AuditAction.VIEW
