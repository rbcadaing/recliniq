## MODIFIED Requirements

### Requirement: Soft-delete columns on every table
Every application table SHALL have a nullable `deleted_at` timestamp (with time zone) and a nullable `deleted_by` actor identifier. The only tables without them SHALL be those on an explicit exemption list, where each entry records its reason. The list SHALL contain exactly:
- the rate-limit counter table: short-lived operational counters that must be purged;
- the audit log table: append-only, so its entries are never deleted at all, not even softly.

Migration bookkeeping tables are not application tables.

#### Scenario: New table without soft-delete columns
- **WHEN** a developer adds an application table that lacks `deleted_at` or `deleted_by` and is not on the exemption list
- **THEN** the automated test suite fails and names the table

#### Scenario: Active record
- **WHEN** a record is created
- **THEN** its `deleted_at` and `deleted_by` are both null

#### Scenario: Audit log is exempt
- **WHEN** the test suite checks the audit log table for soft-delete columns
- **THEN** it passes because the table is on the exemption list with a documented reason
