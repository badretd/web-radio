# Proposed API contract

The API is versioned under `/api/v1`. JSON uses UUID strings, RFC 3339 UTC
timestamps, and integer milliseconds. Errors use one stable envelope:

```json
{
  "error": {
    "code": "asset_missing",
    "message": "The scheduled asset is unavailable",
    "request_id": "01...",
    "details": {}
  }
}
```

List endpoints use cursor pagination. Mutations accept an `Idempotency-Key` where
retry is expected. Draft updates require `If-Match`; responses return `ETag`.

## Authentication and account

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/auth/login` | Authenticate and start a device session. |
| POST | `/auth/register` | Create an account and return its one-time recovery key. |
| POST | `/auth/recover` | Replace a password, revoke sessions, and rotate the recovery key. |
| POST | `/auth/refresh` | Rotate refresh token and issue access token. |
| POST | `/auth/logout` | Revoke current session. |
| GET | `/me` | Current user, memberships, and devices. |
| DELETE | `/me/sessions/{session_id}` | Revoke one owned session. |

## Station and catalog

| Method | Path | Minimum role |
| --- | --- | --- |
| POST | `/stations` | authenticated user (becomes owner) |
| GET | `/stations/{station_id}` | listener |
| POST | `/stations/{station_id}/invitations` | admin |
| POST | `/stations/{station_id}/catalog/imports:preview` | admin |
| POST | `/stations/{station_id}/catalog/imports:publish` | admin |
| GET | `/stations/{station_id}/catalog/manifest` | listener |

Manifest responses include station ID, catalog version, generated time, assets,
and an ETag. Clients use `If-None-Match` for efficient refresh.

## Schedule

| Method | Path | Minimum role |
| --- | --- | --- |
| GET/PUT | `/stations/{station_id}/schedule/draft` | scheduler |
| POST | `/stations/{station_id}/schedule/draft:validate` | scheduler |
| POST | `/stations/{station_id}/schedule/draft:publish` | scheduler |
| GET | `/stations/{station_id}/schedule` | listener |
| POST | `/stations/{station_id}/offline-entitlements` | listener |

`GET .../schedule?from=<utc>&to=<utc>` returns the newest revision applicable to
the requested range, item snapshots, server time, and revision ETag. Limit ranges
(for example, 31 days) to bound responses.

## Playback and telemetry

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/time` | Server UTC time for offset sampling. |
| POST | `/stations/{station_id}/playback-sessions` | Start a session. |
| POST | `/playback-sessions/{id}/events:batch` | Idempotent event upload. |
| PATCH | `/playback-sessions/{id}` | End a session. |
| GET | `/stations/{station_id}/metrics` | Admin aggregates. |
| GET | `/stations/{station_id}/metrics/me` | Listener's own history. |
| POST | `/stations/{station_id}/catalog/uploads:publish` | Upload and publish hosted audio (admin, multipart). |
| DELETE | `/stations/{station_id}/content` | Permanently clear catalog, schedules, hosted audio, and playback data (owner). |
| PATCH | `/stations/{station_id}/public` | Enable or disable anonymous listening. |
| GET | `/public/stations` | List public stations anonymously. |
| GET | `/public/stations/{id}/now` | Current and next public track. |
| GET | `/public/stations/{id}/assets/{asset_id}/audio` | Hosted audio with range support. |
| POST | `/public/stations/{id}/events` | Anonymous bounded web-player telemetry. |

Batch size and request body size are capped. Unknown or duplicate event IDs are
reported per item without failing valid entries.

## Notifications

`GET /api/v1/ws` upgrades to a WebSocket after normal authentication. Clients
subscribe to authorized station IDs. Messages contain only invalidations such as
`catalog.published`, `schedule.published`, and `membership.revoked`; clients fetch
the authoritative HTTP resource after receiving one. Polling remains required as
a recovery mechanism.
