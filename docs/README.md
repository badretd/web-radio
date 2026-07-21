# Web Radio documentation

Web Radio is a synchronized, schedule-driven public radio. Administrators upload
station-owned audio, manage the catalog and schedule in a web console, and expose
an anonymous browser player. The CLI local-file player remains available.

## Start here

- [Product and workflows](product.md) — scope, actors, and user journeys.
- [Architecture](architecture.md) — modules, boundaries, and deployment model.
- [Catalog and scheduling](catalog-and-scheduling.md) — scanning, manifests,
  shows, voice drops, and schedule revisions.
- [Playback and synchronization](playback-and-sync.md) — online/offline playback,
  clock handling, and recovery.
- [API contract](api.md) — proposed HTTP and WebSocket surface.
- [Data model](data-model.md) — SQLAlchemy/PostgreSQL entities and invariants.
- [Authentication and access control](access-control.md) — tokens, roles,
  station membership, and device security.
- [Observability and privacy](metrics-and-privacy.md) — listening events,
  dashboards, retention, and consent.
- [Delivery plan](delivery-plan.md) — implementation order and acceptance tests.

## Product boundary

Public stations upload and stream audio from server storage. Files are stored
under opaque keys and exposed only through public-station asset routes. Private
local playback can still match files by content hash without uploading them.

Local playback is not, by itself, a guarantee that use is lawful. Operators and
listeners are responsible for having permission to possess and play the audio;
the product must not be described as a way to evade copyright rules.

## Terminology

| Term              | Meaning                                                             |
| ----------------- | ------------------------------------------------------------------- |
| Station           | One radio configuration, membership list, catalog, and schedule.    |
| Asset             | A locally stored track, voice drop, jingle, or silence placeholder. |
| Catalog           | Server-side metadata and hashes for a station's assets.             |
| Manifest          | Versioned snapshot used to reconcile local files with the catalog.  |
| Schedule item     | An asset placed on an absolute UTC timeline.                        |
| Schedule revision | Immutable published snapshot of a time range.                       |
| Device            | A registered player installation belonging to one user.             |
| Playback session  | A device's bounded period of listening to one station.              |
