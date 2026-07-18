# Data model

Use UUID primary keys for externally referenced objects and integer sequence
columns for station-local versions. All tables have `created_at`; mutable tables
also have `updated_at`. Foreign keys are enforced and deletion defaults to
restrict or soft-delete where history references the row.

| Entity | Important fields and constraints |
| --- | --- |
| `users` | email (normalized unique), password hash, status |
| `stations` | name, IANA timezone, owner user ID, retention days |
| `memberships` | station ID, user ID, role; unique pair |
| `devices` | user ID, label, platform, revoked timestamp, last seen |
| `sessions` | user/device, refresh family, token hash, expiry, revoked |
| `invitations` | station, role, token hash, expiry, accepted timestamp |
| `assets` | station, UUID, kind, SHA-256, byte size, duration, metadata, status |
| `catalog_versions` | station, version, publisher, published timestamp |
| `catalog_entries` | catalog version, asset, immutable metadata snapshot |
| `schedule_drafts` | station, version for optimistic concurrency |
| `draft_items` | draft, asset, start UTC, cue-in/out, notes |
| `schedule_revisions` | station, revision, catalog version, covered range, publisher |
| `schedule_items` | revision, asset snapshot, start UTC, cue-in/out, position |
| `offline_entitlements` | station, device, revision, range, expiry, token ID |
| `playback_sessions` | station, user, device, start/end, applied revision |
| `playback_events` | event UUID, session, type, event time, position, details |
| `audit_events` | station, actor, action, target, timestamp, safe JSON details |

## Key invariants

- Asset hash is unique within a station for active assets; identical bytes map to
  one asset even when several local filenames exist.
- Catalog and schedule version numbers increase monotonically per station.
- Published catalog entries and schedule items are immutable.
- A schedule item belongs to the same station as its asset and revision.
- Published item intervals in a revision do not overlap.
- Event UUID is globally unique, making offline retries idempotent.
- Event timestamps record both client-estimated server time and server receipt
  time; client time is never trusted for authorization.

SQLite cannot express every invariant cleanly. Enforce them in service-layer
transactions and integration tests as well as with unique/check constraints.
Publishing should use `BEGIN IMMEDIATE` to serialize writers in the SQLite phase.

## Migration rules

Alembic migrations are mandatory from the first schema. Never use `create_all()`
as a production migration mechanism. Every migration must have an upgrade path,
document backup requirements for destructive transformations, and be tested from
the previous released database version.

