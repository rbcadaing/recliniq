## Context

See proposal.md (Why) for motivation and `specs/audit-trail/spec.md` for the required behavior.

Current state that shapes the approach:
- There are six soft-deletable tables: `users`, `doctor_profiles`, `specializations`, `email_verification_tokens`, `password_reset_tokens`, and `refresh_tokens`. All have UUID keys. `doctor_profiles` uses `user_id` as its primary key; every other table uses `id`.
- Many writes bypass the ORM unit of work. `app/infrastructure/accounts/repositories.py` uses bulk `update(...)` statements to verify emails, change password hashes, mark tokens used, and revoke refresh-token families. SQLAlchemy `before_flush` / `after_flush` events never see those writes.
- Each request runs in one transaction (`Database.session`: commit on success, roll back on error). The rate limiter uses its own connection, but only for the exempt `rate_limit_counters` table.
- The soft-delete foundation already uses the pattern this design copies: a shared PL/pgSQL trigger function, a migration helper that attaches it to each table, and a test that fails when a table lacks the trigger.
- API integration tests override `get_session` with a rolled-back session. Anything wired only inside `get_session` does not run in those tests.
- `Role.ADMIN` exists in the domain and in the `users.role` check constraint, but no endpoint checks roles yet, and no flow creates admins.

## Goals / Non-Goals

**Goals:**
- Complete capture: no code path, ORM or not, can change an audited row without producing an entry, and the entry commits or rolls back with the change.
- Feature code needs no audit calls for writes. Opting a new table in takes one migration helper call, and a test enforces it.
- Clean layering holds: routers and services never import infrastructure, and the domain stays pure.

**Non-Goals:**
- Recording reads other than explicit `record_view` calls. Nothing is audited at the SELECT level.
- Protecting the audit log from a database superuser. The triggers stop the application and ordinary SQL, not someone who can drop triggers. Tamper evidence (hash chains, external shipping) is a possible later hardening.
- Showing human-friendly entity names. `entity_type` is the table name.

## Decisions

### D1. Capture writes with PostgreSQL row triggers, not SQLAlchemy events
A shared `audit_row_change()` trigger function runs `AFTER INSERT OR UPDATE ... FOR EACH ROW` on each audited table and inserts the `audit_logs` row itself.

*Why:* the repositories already use bulk `update()` statements, and the spec requires capture "however the change is written". A trigger sees every row-level change and runs in the same transaction for free. It also matches the existing `prevent_hard_delete()` pattern, so contributors have a single mental model.

*Alternatives considered:*
- ORM `before_flush` listeners plus a `do_orm_execute` hook for bulk statements. Bulk updates have no old values and no row IDs unless every statement adds `RETURNING` and a pre-select. That is fragile, and raw SQL is still missed.
- Explicit audit calls in every service. Easy to forget, and the coverage test could not check it.

### D2. Configure the trigger per table with arguments; keep the helper small
`migration_helpers.audit_table(table, *, id_column="id", subject_column=None, redact=())` attaches the trigger, passing its arguments through `TG_ARGV`. `unaudit_table(table)` drops it, for downgrades.
- `id_column` handles `doctor_profiles` (keyed by `user_id`).
- `subject_column` names the column holding the user the row is about. For `users` it is `id`. For profiles and tokens it is `user_id`. For `specializations` it is `None`.
- `redact` lists the columns whose values are replaced by `"[redacted]"`.

The function reads `to_jsonb(OLD)` and `to_jsonb(NEW)`, drops `created_at` and `updated_at`, and diffs them key by key into `{"<col>": {"old": …, "new": …}}`. If the diff is empty, it writes nothing. The action is chosen in this order:
1. `create` on INSERT.
2. `soft_delete` when `deleted_at` goes from null to non-null.
3. `restore` when `deleted_at` goes from non-null to null.
4. `update` otherwise.

*Why arguments, not a config table:* everything about the table is visible in its migration and travels with it, and nothing can fall out of sync at runtime.

### D3. Actor and request ID travel as transaction-local settings
The trigger reads `current_setting('recliniq.actor_id', true)` and `current_setting('recliniq.request_id', true)`, treating empty as null. Two things set them:
- **A session-wide `after_begin` listener** (registered like the soft-delete listeners, in `app/infrastructure/audit/context.py`). When a transaction begins, it runs `set_config(..., true)` with the current values of two context variables: the existing `request_id_ctx`, and a new `actor_id_ctx` in `app/core`. This covers every session, including the rolled-back test sessions, without touching `get_session`.
- **`AuditContext.bind_actor(user_id)`**, an application port that the infrastructure adapter implements. It sets `actor_id_ctx` and runs `set_config('recliniq.actor_id', …, true)` on the request's session, because `get_current_user` has usually already started the transaction by loading the user. `get_current_user` calls it through an `AuditContextDep` provider, so `security.py` still imports no infrastructure.

For soft deletes, if no actor is bound, the trigger falls back to `NEW.deleted_by`. That way system-initiated deletes that record a `deleted_by` stay attributed.

*Alternatives considered:*
- Binding in `get_session`. API tests override it, so the request ID scenario could not be tested.
- Passing the actor into every repository call. That spreads audit plumbing across every feature.

### D4. `audit_logs` table and append-only enforcement
Columns:
- `id` (uuid, default `gen_random_uuid()`)
- `occurred_at` (timestamptz, default `clock_timestamp()`, so entries within one transaction stay ordered)
- `actor_id` (uuid, null)
- `action` (text with a check constraint)
- `entity_type` (text)
- `entity_id` (uuid)
- `subject_id` (uuid, null)
- `changes` (jsonb, not null, default `{}`)
- `request_id` (text, null)

No foreign keys, matching `deleted_by`: entries must outlive anything they mention, and inserting from a trigger must never fail on a constraint.

Indexes, all ending in `occurred_at DESC`:
- `(occurred_at DESC)`
- `(actor_id, occurred_at DESC)`
- `(subject_id, occurred_at DESC)`
- `(entity_type, entity_id, occurred_at DESC)`

The table gets no `SoftDeleteMixin`. It joins `SOFT_DELETE_EXEMPT_TABLES` with the reason "append-only; never deleted". A `prevent_audit_log_change()` function is attached `BEFORE UPDATE OR DELETE FOR EACH ROW` and `BEFORE TRUNCATE FOR EACH STATEMENT`, and raises `restrict_violation`. Unlike `prevent_hard_delete`, it has **no** maintenance override setting; changing history requires a migration that drops the trigger, which is visible in review. `DROP TABLE` in the downgrade still works.

The ORM model (`AuditLogModel` in `app/infrastructure/audit/models.py`) mirrors those server defaults, so `alembic check` stays clean. It is imported in `app/infrastructure/db/models.py`.

### D5. Views are recorded by an explicit port
`AuditRecorder.record_view(*, actor_id, entity_type, entity_id, subject_id)` is an application port. Its adapter inserts an `AuditLogModel` row (action `view`, empty `changes`, `request_id` from the context variable) into the request's session. It therefore commits with the request, and if the request fails the view entry rolls back with it. This is accepted: the response that would have shown the data was never sent.

Nothing calls the port in production yet. It is covered by integration tests, and the README states the rule for the medical-records story.

### D6. Admin query: thin service, offset pagination
Layers:
- **Domain** (`app/domain/audit/`): `AuditAction` (StrEnum), `AuditEntry` (frozen dataclass), and `AuditLogFilter`. `AuditLogFilter` validates that `occurred_from < occurred_to` and that both bounds are timezone-aware, and raises `DomainValidationError` otherwise.
- **Application** (`app/application/audit/`): `AuditLogReader.search(filter, limit, offset)` (port) and the `ListAuditLogs` service.
- **Infrastructure**: `SqlAuditLogReader` builds the `WHERE` clause, orders by `occurred_at DESC, id DESC`, and fetches `limit + 1` rows to compute `has_more`.
- **Presentation**: router `app/presentation/api/v1/admin_audit.py`, `GET /api/v1/admin/audit-logs`. `limit` (1–200, default 50) and `offset` (≥ 0) are validated by FastAPI, and their errors use the existing 422 envelope. The response is `{"items": [...], "limit", "offset", "has_more"}`.

*Why offset rather than a cursor:* it is admin-only, low-volume, and always narrowed by filters. Offset is simpler for an admin UI later. The ordering is fully deterministic, so pages are stable while no new entries arrive, which is exactly what the spec promises.

### D7. `require_role` as the first role check
`security.py` gains `require_role(*roles: Role)`, which returns a dependency. It resolves `CurrentUserDep` and raises `PermissionDeniedError` (403 `permission_denied`) if the user's role is not in `roles`. `AdminUserDep = Annotated[User, Depends(require_role(Role.ADMIN))]`. US-01.4 extends this rather than replacing it. The role is checked on the reloaded user, not the JWT claim, so a demotion takes effect immediately.

### D8. Guards in the test suite
The integration tests query the migrated database (`pg_trigger`, `information_schema`) and check that:
- every table with `deleted_at` has the `<table>_audit` trigger;
- for every audited table, every column whose name matches `password`, `secret`, or ends in `_hash` is listed in that trigger's redaction argument. This catches a new secret column that someone forgot to redact.

These mirror the existing hard-delete trigger coverage test.

## Risks / Trade-offs

- [Write amplification: every audited write is two inserts, and refresh-token rotation adds an entry per active user about every 15 minutes] → Acceptable at clinic scale. The indexes are chosen for the admin filters. Retention or partitioning is a follow-up before launch.
- [Patient data values are duplicated into `changes`] → The log is append-only and admin-only. Future medical tables can pass sensitive clinical columns in `redact`, or a later "names-only" helper option can be added. Revisit in the medical-records story.
- [Trigger logic is in PL/pgSQL, outside mypy and ruff] → Covered by integration tests for each action, redaction, the no-op update, the `doctor_profiles` id column, and rollback. The function lives in one migration with a docstring.
- [A forgotten `bind_actor` path (an endpoint that authenticates some other way) records a null actor] → All authenticated routes use `CurrentUserDep`, which binds the actor. The README says so.
- [Existing rows have no history] → Expected: history starts at this migration. The proposal marks backfill out of scope.
- [No way to create an admin yet, so the endpoint is unusable in local dev without SQL] → Tests create admins directly. The README documents a one-line `UPDATE users SET role = 'admin' ...` for local use. An admin bootstrap command can come with US-01.4 or US-01.6.
- [Settings leak across transactions on a pooled connection] → `set_config(..., true)` is transaction-local, so it resets at commit or rollback.

## Migration Plan

One Alembic revision:
1. Create `audit_logs` and its indexes.
2. Create `audit_row_change()` and `prevent_audit_log_change()`, and attach the append-only triggers.
3. Call `audit_table(...)` for the six existing soft-deletable tables, with their id, subject, and redaction settings:
   - `users`: redact `password_hash`, subject `id`
   - `doctor_profiles`: id `user_id`, subject `user_id`
   - `specializations`: no subject
   - all three token tables: subject `user_id`, redact `token_hash`

Downgrade reverses the steps in order: unaudit the six tables, drop the triggers and functions, then drop the table. CI's downgrade/upgrade round trip covers it. Deployment needs no data migration and nothing else.

Rollback: downgrading one revision removes auditing completely. Audit entries are lost on downgrade, which is acceptable before launch.
