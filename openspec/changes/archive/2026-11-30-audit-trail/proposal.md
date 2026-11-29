## Why

RecliniQ will hold patient health data, which the Data Privacy Act treats as sensitive personal information. The clinic must be able to show who created, changed, viewed, deleted, or restored that data, and when. US-00.3 (project board, Epic 0, P1) adds an append-only audit trail. It is cheapest to add now, while there are six tables and no medical records yet. Every table added later (patients, schedules, bookings, records) is then audited from its first migration instead of being retrofitted.

**Sequencing:** builds on US-00.2. The soft-delete repository methods were left as the places to plug auditing in. Builds on US-01.3 for the signed-in user. Comes before US-01.4 (RBAC), which will generalize the admin check added here and log denied access through the same trail.

## What Changes

- **Audit log table** (`audit_logs`). Each entry stores:
  - the actor (the signed-in user, or null for anonymous and system actions)
  - the action: `create`, `update`, `soft_delete`, `restore`, or `view`
  - the entity type (table name) and entity id
  - the subject: the user the data is about, used for the "filter by patient" criterion
  - the changed fields, with old and new values
  - the timestamp and the request ID
- **Automatic change capture**. Database triggers on every audited table record inserts and updates, including the ORM bulk `update()` statements the accounts repositories already use and raw SQL. A soft delete is recorded as `soft_delete`, an undelete as `restore`, and other updates as `update`. An update that changes nothing except `updated_at` writes no entry.
- **Secrets are redacted**. Columns such as `password_hash` and `token_hash` show up as changed, but their values are stored as `"[redacted]"`.
- **Actor and request context**. Each request's database transaction carries the request ID and, once authenticated, the actor's ID, so triggers can attribute changes without every service passing them through.
- **Recording views**. An application port, `AuditRecorder.record_view(...)`, lets a service log that a user viewed a record. No medical records or attachments exist yet. This story provides the port and its tests, and the medical-records story must call it on every read of a record or attachment.
- **Append-only**. Database triggers reject `UPDATE`, `DELETE`, and `TRUNCATE` on `audit_logs`. The app has no code path that edits or removes entries. The table is exempt from soft delete because entries are never deleted at all.
- **Coverage guard**. Every soft-deletable table in the migrated database must have the audit trigger (enforced by a test, like the hard-delete trigger). New tables opt in with a migration helper, `audit_table(...)`.
- **Admin query endpoint**. `GET /api/v1/admin/audit-logs` filters by actor, subject (patient), entity type, action, and a date range. Results are newest first and paginated.
  - Only users with the `admin` role can call it. Anyone else gets `403 permission_denied`, and unauthenticated callers get `401`.
  - It adds a small `require_role` dependency that US-01.4 will generalize.
  - Backend only: no admin UI in this story.

Out of scope:
- An admin UI for the audit log.
- Retention and archival policy.
- Logging denied access attempts (US-01.4).
- Logging logins and other auth events that don't change rows.
- Tamper-evident hash chaining.
- Backfilling history for rows that exist before this migration.

## Capabilities

### New Capabilities
- `audit-trail`: capturing create, update, soft-delete, and restore events automatically; recording views; what each entry contains and how secrets are redacted; attributing the actor and request; the append-only guarantee; the coverage rule for new tables; and the admin audit-log query endpoint.

### Modified Capabilities
- `soft-delete`: the exemption list is no longer empty. It now names `rate_limit_counters`, added in US-01.1 without a spec update, and `audit_logs`, which is append-only and never deleted.

## Impact

- **Backend**:
  - New `audit` feature slice across layers:
    - domain: `AuditEntry`, `AuditAction`
    - application: `AuditRecorder` and `AuditLogReader` ports, plus the `ListAuditLogs` service
    - infrastructure: the ORM model, repository, and transaction-context adapter
    - presentation: the admin router, schemas, `require_role`/`AdminUserDep`, and wiring in `dependencies.py`
  - `get_session` tags the transaction with the request ID, and `get_current_user` tags it with the actor.
- **Database**: one Alembic revision. It adds:
  - the `audit_logs` table and its indexes
  - the `audit_row_change()` trigger function
  - the append-only triggers
  - audit triggers on the six existing soft-deletable tables
  - new migration helpers `audit_table` and `unaudit_table`
- **API**: one new admin endpoint. The OpenAPI snapshot changes, and the frontend's `src/api/generated/schema.ts` is regenerated, but no frontend code changes.
- **Tests and docs**:
  - New tests: an audit trigger coverage test, an append-only test, capture and redaction tests, and admin endpoint tests.
  - `backend/README.md` gets an "Audit trail" section, `CLAUDE.md` gets a convention bullet, and `docs/ci.md` covers the new coverage-test failure.
- **Performance**: one extra insert per audited row change. That is acceptable at clinic scale. Refresh-token rotation adds about one entry per active user every 15 minutes.
- **Follow-ups**:
  - US-01.4 generalizes `require_role` and logs denied access.
  - The medical-records story must call `record_view`.
  - Decide on a retention policy before launch.
