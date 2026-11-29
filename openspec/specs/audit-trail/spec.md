# audit-trail Specification

## Purpose

Records who created, changed, viewed, soft-deleted, or restored RecliniQ data, and when, in an append-only log that admins can search. This supports Data Privacy Act accountability for patient data.

## Requirements

### Requirement: Audit entry contents
Each audit entry SHALL record:
- the actor: the identifier of the user who caused the event, or null for anonymous requests and system actions. The actor is the signed-in user. In flows without a sign-in token, it is the user the request proved to be: a correct password at login, a valid refresh token, or a valid emailed link (email verification, password reset). A request that proves no identity, such as sign-up, a forgot-password request, or a replayed refresh token, has a null actor;
- the action: one of `create`, `update`, `soft_delete`, `restore`, `view`;
- the entity type and the entity identifier;
- the subject: the identifier of the user the data is about, or null when the data is about no particular user;
- the changed fields: for each field, its old value and its new value;
- the time of the event;
- the request ID of the API request that caused it, or null outside a request.

#### Scenario: Entry for an authenticated change
- **WHEN** a signed-in user's request changes a record
- **THEN** the entry holds that user as actor, the entity type and identifier, the subject, the changed fields, the event time, and the request ID echoed in the response's `X-Request-ID` header

#### Scenario: Entry for an anonymous or system change
- **WHEN** a record changes during a request that proves no identity (such as sign-up) or outside any request
- **THEN** the entry's actor is null

#### Scenario: Entry for a sign-in flow
- **WHEN** a user logs in, refreshes or ends their session, verifies their email, or resets their password through a valid link
- **THEN** the entries for the changes that request makes have that user as actor

### Requirement: Creates and updates are captured automatically
Every create and update of a row in an audited table SHALL produce exactly one audit entry in the same transaction as the change. This SHALL hold however the change is written, including bulk update statements and raw SQL. If the change is rolled back, its entry SHALL be rolled back too. For a create, the changed fields SHALL list every column with a null old value. For an update, the changed fields SHALL list only the columns whose values changed. Bookkeeping timestamps (`created_at`, `updated_at`) SHALL be excluded from the changed fields. An update that changes no other column SHALL produce no entry.

#### Scenario: Record created
- **WHEN** a doctor signs up and their user record is created
- **THEN** an audit entry with action `create` exists for that user record, and its changed fields contain the new values

#### Scenario: Bulk update captured
- **WHEN** a user verifies their email and the system sets `email_verified_at` with a bulk update statement
- **THEN** an audit entry with action `update` exists whose changed fields contain only `email_verified_at`, with its old and new values

#### Scenario: Update that changes nothing
- **WHEN** a record is saved with the same values it already had
- **THEN** no audit entry is written

#### Scenario: Rolled-back change
- **WHEN** a request changes a record and then fails, so its transaction is rolled back
- **THEN** no audit entry for that change remains

### Requirement: Soft deletes and restores are distinguished
An update that marks a record deleted SHALL be recorded with action `soft_delete`. An update that clears a record's deletion SHALL be recorded with action `restore`. Re-deleting an already-deleted record through the soft-delete operation changes nothing and SHALL produce no entry. A statement that overwrites the deletion time of a record that is already deleted is recorded as an `update`.

#### Scenario: Soft delete recorded
- **WHEN** a user soft-deletes a record
- **THEN** an audit entry with action `soft_delete` is written for that record, with `deleted_at` and `deleted_by` among its changed fields and that user as actor

#### Scenario: Restore recorded
- **WHEN** a soft-deleted record is restored
- **THEN** an audit entry with action `restore` is written for that record

### Requirement: Secret values are redacted
Columns holding secrets (such as passwords, tokens, keys, one-time codes, seeds, and their hashes) SHALL appear in the changed fields when they change, but their old and new values SHALL be stored as the literal `"[redacted]"`. No secret or secret hash SHALL be stored in the audit log.

#### Scenario: Password change
- **WHEN** a user resets their password
- **THEN** the audit entry lists `password_hash` as changed, and both of its values are `"[redacted]"`

#### Scenario: Token created
- **WHEN** a refresh token or a verification token is created
- **THEN** the create entry's `token_hash` value is `"[redacted]"`

### Requirement: Views of protected records are recorded
The system SHALL provide a way for application services to record that a user viewed a record. A view entry has action `view`, the viewer as actor, the record's entity type and identifier, the subject, and no changed fields. Every read of a patient's medical record or attachment SHALL record a view entry. This obligation applies to the features that introduce those records.

#### Scenario: View recorded
- **WHEN** a service records that a user viewed a record about a patient
- **THEN** an audit entry with action `view`, that user as actor, and that patient as subject exists after the request completes

### Requirement: Audit entries are append-only
Audit entries SHALL NOT be editable or deletable through the application. The database SHALL reject any statement that updates, deletes, or truncates audit entries, whatever code issues it. The application SHALL expose no operation that changes or removes an entry.

#### Scenario: Update rejected by the database
- **WHEN** any database client tries to update an audit entry
- **THEN** the statement fails and the entry is unchanged

#### Scenario: Delete rejected by the database
- **WHEN** any database client tries to delete or truncate audit entries
- **THEN** the statement fails and the entries remain

#### Scenario: No API to change entries
- **WHEN** a client sends a write request (`POST`, `PUT`, `PATCH`, or `DELETE`) to the audit log endpoint, even as an admin
- **THEN** the request is rejected with `405`, and no entry changes

### Requirement: Every audited table is covered
Every soft-deletable application table SHALL have automatic audit capture. A test SHALL fail, naming the table, if a soft-deletable table in the migrated database lacks it. A test SHALL also fail, naming the table and column, if an audited table's entity identifier or subject column does not exist or is not a UUID, or if an audited column whose name suggests a secret is not redacted.

#### Scenario: New table without audit capture
- **WHEN** a developer adds a soft-deletable table whose migration does not enable audit capture
- **THEN** the automated test suite fails and names the table

#### Scenario: Misconfigured key column
- **WHEN** a migration enables audit capture with an entity identifier or subject column that does not exist or is not a UUID
- **THEN** the automated test suite fails and names the table and column

#### Scenario: Unredacted secret column
- **WHEN** an audited table has a column whose name suggests a secret (for example `api_key` or `totp_seed`) and the migration does not redact it
- **THEN** the automated test suite fails and names the table and column

### Requirement: Admin can search the audit log
The system SHALL provide `GET /api/v1/admin/audit-logs`, which returns audit entries newest first, paginated with `limit` (default 50, maximum 200) and `offset` (maximum 10,000; deeper results require narrower filters). It SHALL accept these optional filters, combined with AND:
- `actor_id` (the user who acted);
- `subject_id` (the patient or other user the data is about);
- `entity_type`;
- `action`;
- `occurred_from` and `occurred_to`: an inclusive lower bound and an exclusive upper bound on the event time, as timezone-aware timestamps.

Only signed-in users with the `admin` role SHALL be able to call it. Each returned entry SHALL include every field listed under "Audit entry contents" plus its own identifier. Invalid filter values SHALL be rejected with `422` in the standard error envelope.

#### Scenario: Filter by patient and date range
- **WHEN** an admin requests entries with a `subject_id` and an `occurred_from`/`occurred_to` range
- **THEN** only entries about that subject with event times in that range are returned, newest first

#### Scenario: Filter by user
- **WHEN** an admin requests entries with an `actor_id`
- **THEN** only entries caused by that user are returned

#### Scenario: Non-admin rejected
- **WHEN** a signed-in user without the `admin` role calls the endpoint
- **THEN** the response is `403` with error code `permission_denied`, and no entries are returned

#### Scenario: Unauthenticated rejected
- **WHEN** the endpoint is called without a valid access token
- **THEN** the response is `401`

#### Scenario: Invalid range
- **WHEN** an admin sends an `occurred_from` that is not before `occurred_to`, a naive timestamp, a `limit` above 200, or an `offset` above 10,000
- **THEN** the response is `422` in the standard error envelope

#### Scenario: Pagination
- **WHEN** more entries match than `limit`
- **THEN** the response returns `limit` entries and indicates whether more exist, and requesting the next `offset` returns the following entries without gaps or repeats as long as no new entries are written
