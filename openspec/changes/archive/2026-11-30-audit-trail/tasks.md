## 1. Domain and application layer

- [x] 1.1 Add `app/domain/audit/` with `AuditAction` (StrEnum: `create`, `update`, `soft_delete`, `restore`, `view`), a frozen `AuditEntry` dataclass, and `AuditLogFilter`. The filter raises `DomainValidationError` when a bound is naive or `occurred_from >= occurred_to`. Verify with unit tests in `tests/unit/test_audit_domain.py`, then run `uv run mypy` and `uv run lint-imports` (the domain must stay pure).
- [x] 1.2 Add `app/application/audit/ports.py` with the `AuditRecorder` (`record_view`), `AuditLogReader` (`search`), and `AuditContext` (`bind_actor`) protocols, and an `AuditLogPage` result type. Add `app/application/audit/services.py` with `ListAuditLogs`. Verify with unit tests using a fake reader: the filter, limit, and offset are passed through, and `has_more` is returned. Run `uv run mypy`.
- [x] 1.3 Add `actor_id_ctx` (a `ContextVar[uuid.UUID | None]`) next to `request_id_ctx` in `app/core`, and reset it per request in `RequestContextMiddleware`. Verify with a unit test that a value set in one request does not leak into the next.

## 2. Database: table, triggers, helpers

- [x] 2.1 Add `AuditLogModel` in `app/infrastructure/audit/models.py` (D4 columns, server defaults `gen_random_uuid()` and `clock_timestamp()`, the action check constraint, and the four indexes). Import it in `app/infrastructure/db/models.py`, and add `audit_logs` to `SOFT_DELETE_EXEMPT_TABLES` with the reason "append-only; never deleted". Verify that `tests/unit/test_soft_delete_coverage.py` passes.
- [x] 2.2 Add `audit_table(table, *, id_column="id", subject_column=None, redact=())` and `unaudit_table(table)` to `app/infrastructure/db/migration_helpers.py`, with a module docstring like the hard-delete helpers. Verify with unit tests of the SQL they generate (trigger name `<table>_audit`, arguments quoted, and an empty `redact` handled).
- [x] 2.3 Generate the Alembic revision. Add to it:
  - the `audit_row_change()` function (D2 diff, ignoring `created_at`/`updated_at`; action order create → soft_delete → restore → update; no entry when nothing changed; actor from `recliniq.actor_id`, falling back to `NEW.deleted_by` on soft delete; request ID from `recliniq.request_id`)
  - `prevent_audit_log_change()` with its row-level UPDATE/DELETE trigger and statement-level TRUNCATE trigger
  - `audit_table(...)` for the six existing tables, using the settings in the design's Migration Plan
  - a downgrade that reverses all of it in order

  Verify that `alembic upgrade head` → `downgrade -1` → `upgrade head` succeeds and that `alembic check` reports no drift.

## 3. Infrastructure adapters

- [x] 3.1 Add `app/infrastructure/audit/context.py`:
  - a session-wide `after_begin` listener that runs `set_config('recliniq.request_id'/'recliniq.actor_id', …, true)` from the context variables;
  - `SqlAuditContext.bind_actor(user_id)`, which sets `actor_id_ctx` and runs `set_config` on the given session.

  Register the listener the way `soft_delete` is registered (imported by `db/models.py` and `database.py`). Verify with an integration test: inside a transaction begun with `request_id_ctx` set, `current_setting('recliniq.request_id', true)` returns that value, and after `bind_actor` the actor setting matches.
- [x] 3.2 Add `SqlAuditRecorder` (`record_view` inserts an `AuditLogModel` with action `view`, empty `changes`, and the request ID from the context variable) and `SqlAuditLogReader` (AND-ed filters, ordered by `occurred_at DESC, id DESC`, fetching `limit + 1` rows for `has_more`). Verify with integration tests: a view entry is written and rolls back with its transaction; each filter narrows the results; the range is inclusive at the start and exclusive at the end; pages don't overlap.

## 4. Trigger behavior tests

- [x] 4.1 Add `tests/integration/test_audit_capture.py`. It covers:
  - a `users` insert gives a `create` entry with every column, `password_hash` set to `"[redacted]"`, and subject = id;
  - the bulk `update()` in `mark_email_verified` gives an `update` entry with only `email_verified_at`;
  - an update that changes only `updated_at`, or nothing, gives no entry;
  - `soft_delete()` gives a `soft_delete` entry with `deleted_at`/`deleted_by`, and `restore()` gives a `restore` entry;
  - re-deleting an already-deleted row gives no entry;
  - a `doctor_profiles` change uses `user_id` as both entity_id and subject;
  - a `refresh_tokens` insert redacts `token_hash`;
  - a rolled-back transaction leaves no entries;
  - the actor is null when no actor is bound, and equals the bound user otherwise.

  Verify that they pass with `TEST_DATABASE_URL` set.
- [x] 4.2 Add append-only tests: `UPDATE`, `DELETE`, and `TRUNCATE` on `audit_logs` each fail with `restrict_violation`, and the rows are unchanged afterwards. The `recliniq.allow_hard_delete` override must **not** bypass the delete trigger. Verify that they pass.
- [x] 4.3 Add coverage guards (D8) that query the migrated database:
  - every table with a `deleted_at` column has a `<table>_audit` trigger;
  - for every audited table, every column matching `password|secret|_hash$` is in that trigger's redaction arguments.

  Verify both pass. Then temporarily remove one `audit_table` call or one redaction entry, confirm the matching test fails and names the table or column, and restore the call.

## 5. Presentation: role check, actor binding, endpoint

- [x] 5.1 In `presentation/dependencies.py`, add the providers `AuditContextDep`, `AuditRecorderDep`, and `ListAuditLogsDep`. In `security.py`, make `get_current_user` call `bind_actor(user.id)` after loading the user, and add `require_role(*roles)` and `AdminUserDep` (D7). Verify with `uv run lint-imports` (security.py must not import infrastructure), and with API tests: a doctor calling an admin-only route gets 403 `permission_denied`; a request without a token gets 401.
- [x] 5.2 Add the router `app/presentation/api/v1/admin_audit.py` and its response schemas, mapping to `GET /api/v1/admin/audit-logs` (query params `actor_id`, `subject_id`, `entity_type`, `action`, `occurred_from`, `occurred_to`, `limit` 1–200 default 50, `offset` ≥ 0; response `{items, limit, offset, has_more}`). Register it in `router.py`. Verify with API integration tests in `tests/integration/test_audit_api.py`:
  - as an admin, filter by subject + date range and by actor;
  - an invalid range, a naive timestamp, or `limit=201` each give 422 in the error envelope;
  - pagination returns `has_more`;
  - `POST`/`PATCH`/`DELETE` to the path give 405;
  - an end-to-end check: an authenticated request that changes a row produces an entry whose `actor_id` is the caller and whose `request_id` equals the response's `X-Request-ID`.
- [x] 5.3 Run `uv run python -m scripts.export_openapi`, then `npm run api:generate` in `frontend/`. Verify that `tests/unit/test_openapi_snapshot.py` passes and that `npm run typecheck` passes with the regenerated `schema.ts`.

## 6. Documentation and full check

- [x] 6.1 Add an "Audit trail" section to `backend/README.md`. It covers:
  - what is captured and how;
  - `audit_table(...)` for new tables and choosing `subject_column`/`redact`;
  - the `record_view` obligation for medical records and attachments;
  - append-only enforcement;
  - the local `UPDATE users SET role = 'admin'` tip.

  Add a soft-delete-style convention bullet to `CLAUDE.md`. Add the audit coverage and redaction test failures to `docs/ci.md`, with how to fix each. Verify by reviewing the docs against specs/audit-trail/spec.md.
- [x] 6.2 Run the full local CI set from `backend/`: `uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run lint-imports`, then `TEST_DATABASE_URL=... uv run pytest --cov-fail-under=80`. In `frontend/`, run `npm run lint` and `npm test -- --run`. Verify that everything passes, and that `uvx pre-commit run --all-files` is clean.
