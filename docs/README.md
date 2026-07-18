# Web Radio documentation

Web Radio is a synchronized, schedule-driven player for a trusted group whose
members already possess the same audio library. The server stores catalog and
schedule data, while desktop clients play matching files locally. A web client
provides administration and, where browser file access permits, local playback.

This repository currently contains the design documentation, not an implemented
application. Statements using **MUST**, **SHOULD**, and **MAY** are requirements
for the first implementation.

## Start here

- [Product and workflows](product.md) — scope, actors, and user journeys.
- [Architecture](architecture.md) — modules, boundaries, and deployment model.
- [Catalog and scheduling](catalog-and-scheduling.md) — scanning, manifests,
  shows, voice drops, and schedule revisions.
- [Playback and synchronization](playback-and-sync.md) — online/offline playback,
  clock handling, and recovery.
- [API contract](api.md) — proposed HTTP and WebSocket surface.
- [Data model](data-model.md) — SQLAlchemy/SQLite entities and invariants.
- [Authentication and access control](access-control.md) — tokens, roles,
  station membership, and device security.
- [Observability and privacy](metrics-and-privacy.md) — listening events,
  dashboards, retention, and consent.
- [Delivery plan](delivery-plan.md) — implementation order and acceptance tests.

## Product boundary

The server does not upload or stream music files. It distributes metadata and a
timeline. A client plays a file only after its content hash matches the catalog
entry. Voice drops are treated like any other library asset unless the station
explicitly enables distribution of administrator-owned drop files.

Local playback is not, by itself, a guarantee that use is lawful. Operators and
listeners are responsible for having permission to possess and play the audio;
the product must not be described as a way to evade copyright rules.

## Terminology

| Term | Meaning |
| --- | --- |
| Station | One radio configuration, membership list, catalog, and schedule. |
| Asset | A locally stored track, voice drop, jingle, or silence placeholder. |
| Catalog | Server-side metadata and hashes for a station's assets. |
| Manifest | Versioned snapshot used to reconcile local files with the catalog. |
| Schedule item | An asset placed on an absolute UTC timeline. |
| Schedule revision | Immutable published snapshot of a time range. |
| Device | A registered player installation belonging to one user. |
| Playback session | A device's bounded period of listening to one station. |

