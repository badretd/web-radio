# Delivery plan

## Phase 1: server foundation

- FastAPI application, settings, health checks, SQLAlchemy models, and Alembic.
- SQLite connection policy: WAL, foreign keys, busy timeout, and backup command.
- Users, stations, memberships, device sessions, refresh rotation, and audit log.
- Contract tests proving cross-station access is denied for every resource type.

Exit criterion: an owner can create a station, invite a listener, revoke a device,
and observe revocation at the next access-token expiry.

## Phase 2: catalog and local reconciliation

- Shared scanner library and CLI with incremental SHA-256 hashing.
- Preview/publish import endpoints and immutable catalog manifests.
- Player cache and folder-to-asset mapping with missing/mismatch diagnostics.

Exit criterion: two differently rooted but byte-identical folders reconcile to
the same asset IDs, while modified content is rejected.

## Phase 3: scheduling and synchronized playback

- Draft editor API, validation, optimistic concurrency, and revision publishing.
- Time sampling, absolute timeline engine, local audio adapter, and invalidations.
- Silence/error behavior and reconnection tests with simulated clock skew.

Exit criterion: two players start/seek to the same scheduled position within 250
ms under the defined test network, and neither shifts the timeline after a miss.

## Phase 4: offline mode and telemetry

- Signed offline entitlements and readiness validation.
- Durable client event queue, idempotent batch ingestion, retention jobs, and
  admin/listener metrics views.

Exit criterion: a player completes a downloaded window without the server, then
uploads events exactly once after reconnecting.

## Phase 5: web UI and hardening

- Admin catalog/schedule/metrics UI and supported-browser local web player.
- Rate limits, CSRF/CORS policy, key rotation exercise, backup/restore drill,
  dependency scanning, and privacy copy.

Exit criterion: end-to-end tests cover invite-to-listen, role boundaries, schedule
replacement, offline recovery, and database restore.

## Cross-cutting test matrix

- UTC, positive/negative offsets, DST gaps and repeated local times.
- Empty, duplicate, missing, corrupt, and very large libraries.
- Network loss before/during an item and WebSocket loss with HTTP recovery.
- Clock adjustment, sleep/resume, decoder delay, and unsupported codec.
- Concurrent draft edits, double publish, refresh-token reuse, and user revocation.
- Upgrade from every supported database schema and client cache version.

## Decisions to revisit before public deployment

- supported desktop platforms, audio backends, codecs, and browser matrix;
- exact group size and schedule horizon used for performance targets;
- whether station-owned voice-drop delivery is required;
- email provider, password recovery, and mandatory MFA policy;
- jurisdiction-specific privacy, music licensing, and retention requirements.

