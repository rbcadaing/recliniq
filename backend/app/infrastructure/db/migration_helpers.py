"""Helpers for Alembic migrations.

Every migration that creates a soft-deletable table must call ``protect_from_hard_delete`` for
it in ``upgrade()`` (and ``unprotect_from_hard_delete`` in ``downgrade()`` before dropping it).
The trigger function ``prevent_hard_delete()`` is created by the soft-delete foundation
migration. A test fails if a soft-deletable table in the migrated database lacks the trigger.

Maintenance override (never set by application code): inside a transaction, run
``SET LOCAL recliniq.allow_hard_delete = 'on'`` before the ``DELETE``.
"""

from alembic import op

ALLOW_HARD_DELETE_SETTING = "recliniq.allow_hard_delete"


def trigger_name(table: str) -> str:
    return f"{table}_prevent_hard_delete"


def protect_sql(table: str) -> str:
    return (
        f'CREATE TRIGGER "{trigger_name(table)}" BEFORE DELETE ON "{table}" '
        "FOR EACH ROW EXECUTE FUNCTION prevent_hard_delete()"
    )


def unprotect_sql(table: str) -> str:
    return f'DROP TRIGGER IF EXISTS "{trigger_name(table)}" ON "{table}"'


def protect_from_hard_delete(table: str) -> None:
    op.execute(protect_sql(table))


def unprotect_from_hard_delete(table: str) -> None:
    op.execute(unprotect_sql(table))


# --- Audit trail (US-00.3) -----------------------------------------------------------------
#
# Every soft-deletable table must also call ``audit_table`` in the migration that creates it
# (and ``unaudit_table`` in ``downgrade()``). The trigger function ``audit_row_change()`` is
# created by the audit trail migration; a test fails if a soft-deletable table lacks it.


def audit_trigger_name(table: str) -> str:
    return f"{table}_audit"


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def audit_sql(
    table: str,
    *,
    id_column: str = "id",
    subject_column: str | None = None,
    redact: tuple[str, ...] = (),
) -> str:
    """SQL attaching ``audit_row_change()`` to ``table``.

    Trigger arguments, in order: the entity id column, the subject column ('' for none), then
    every column whose values are stored as ``"[redacted]"``. ``id_column`` and
    ``subject_column`` must be UUID columns: the trigger casts them, so a wrong name or type
    makes every write to the table fail. An integration test checks this for every audited
    table.
    """
    args = ", ".join(_literal(arg) for arg in (id_column, subject_column or "", *redact))
    return (
        f"CREATE TRIGGER {_identifier(audit_trigger_name(table))} AFTER INSERT OR UPDATE "
        f"ON {_identifier(table)} FOR EACH ROW EXECUTE FUNCTION audit_row_change({args})"
    )


def unaudit_sql(table: str) -> str:
    return (
        f"DROP TRIGGER IF EXISTS {_identifier(audit_trigger_name(table))} ON {_identifier(table)}"
    )


def audit_table(
    table: str,
    *,
    id_column: str = "id",
    subject_column: str | None = None,
    redact: tuple[str, ...] = (),
) -> None:
    """Record every insert and update of ``table`` in ``audit_logs``.

    ``subject_column`` names the column holding the user the row is about (the "patient"
    filter); ``redact`` lists secret columns, such as password or token hashes.
    """
    op.execute(audit_sql(table, id_column=id_column, subject_column=subject_column, redact=redact))


def unaudit_table(table: str) -> None:
    op.execute(unaudit_sql(table))
