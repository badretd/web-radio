# Metrics, observability, and privacy

## Playback event model

Players emit bounded state transitions, not a high-frequency position stream:

- `session_started` and `session_ended`;
- `item_started`, `item_completed`, and `item_skipped`;
- `missing_asset`, `decode_error`, and `sync_correction`;
- periodic `heartbeat` (recommended every 60 seconds while playing).

Each event includes a UUID, session/device/station IDs, schedule revision and item
IDs where relevant, client-estimated UTC time, monotonic sequence number, position,
and app version. The server adds receipt time and rejects events for a station the
session cannot access. Free-form fields are size-limited and sanitized.

Listening duration is derived from ordered events and capped at the interval until
the next heartbeat. Do not count an abandoned session indefinitely. Late offline
events may update historical aggregates; dashboards should disclose their cutoff.

## Admin metrics

The initial dashboard should provide:

- unique listeners and listening minutes by hour/day;
- current listeners, with a clearly stated heartbeat delay;
- completion and missing-asset rates by scheduled item;
- player versions, sync correction rate, and error counts;
- per-member history only when the station's disclosed policy permits it.

Metrics are operational estimates, not billing-grade measurements.

## Privacy rules

Before joining, users must see that station admins can access listening activity,
which data is collected, its retention period, and how to leave. Default raw-event
retention is 30 days; retain daily aggregates for 12 months. Owners may shorten
these periods. Purge jobs must delete or anonymize expired data and record only a
non-identifying audit count.

Collect no local paths, directory names, unrelated file metadata, IP-derived
location, or audio content. Treat IP addresses in security logs as sensitive and
keep them briefly. Provide an endpoint or export for a member's own history and a
station-leave flow that applies the documented deletion policy.

## Service observability

Use structured logs with request IDs, route templates, latency, status, and safe
principal IDs. Never log tokens, passwords, invitation secrets, raw authorization
headers, or complete imported metadata payloads. Track API latency/error rate,
PostgreSQL pool saturation, WebSocket connections, event queue lag, and publication errors.
