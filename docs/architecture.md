# Architecture

## Components

### Server

A FastAPI application owns identity, station membership, catalogs, published
schedules, device state, and telemetry. SQLAlchemy 2.x is the persistence layer.
SQLite is suitable for one process and a small group; run schema changes through
Alembic and enable WAL mode, foreign keys, and a busy timeout on every connection.

The server is authoritative for UTC schedule timestamps and revision numbers.
In hosted-station mode it stores audio under opaque server-generated keys and
serves range requests to the anonymous browser player. Local-file playback
remains available for private deployments.

### Local player

The local player is the reference playback implementation. A headless CLI and a
GUI may share one core package containing:

- folder scanning and hash-based reconciliation;
- encrypted credential and device storage;
- API/WebSocket client;
- SQLite cache for manifests, schedules, mappings, and pending events;
- clock-offset estimation and timeline engine;
- platform audio adapter.

The local database stores paths; the server never receives them.

### Web player and admin UI

The web app handles login, membership, catalog review, scheduling, and metrics.
The public browser player consumes hosted audio without an account. The admin UI
handles login, directory upload, catalog review, public/private state, smart
shuffle, and aggregate metrics. Upload requires an explicit rights declaration;
operators remain responsible for licensing and storage security.

## Runtime flow

```text
canonical folder -> scanner -> catalog metadata/hashes -> FastAPI -> SQLite
                                            |
                                            v
admin UI -> draft schedule -> published revision -> player cache
                                                   |
local folder -> hash mapping ----------------------> timeline/audio engine
                                                   |
                         batched listening events -> metrics
```

## Recommended project layout

```text
server/
  app/{api,auth,models,schemas,services}/
  migrations/
player/
  core/{catalog,cache,sync,playback,telemetry}/
  cli/
web/
  src/{api,auth,admin,player}/
tests/{contract,integration,e2e}/
docs/
```

## Deployment

For the initial private deployment, run one FastAPI process behind a TLS reverse
proxy and keep the SQLite file on local durable storage. Do not put SQLite on a
network filesystem. Back up both the database and token-signing configuration.

Move to PostgreSQL when multiple API workers are required, write contention is
measurable, or operational needs exceed single-node failover. SQLAlchemy keeps
that migration practical, but SQLite-specific behavior must have tests.

## Time representation

Persist timestamps as timezone-aware UTC values serialized in RFC 3339 form.
Station timezone is an IANA name used only for editing and display. Resolve DST
ambiguity when publishing; schedule items themselves contain absolute UTC start
times and integer duration milliseconds.
