# Web Radio server

Requires Python 3.10 or newer.

```powershell
python -m venv .venv
.venv\Scripts\pip install -e .
Copy-Item .env.example .env
.venv\Scripts\alembic upgrade head
.venv\Scripts\uvicorn server.app.main:app
```

Open `http://localhost:8000/` for the anonymous player and
`http://localhost:8000/admin` for station management.

Upload a directory from the CLI (the confirmation flag is deliberately
required), then enable the shared schedule:

```powershell
web-radio-player --server http://localhost:8000 upload-directory STATION_ID "D:\Music" --rights-confirmed
web-radio-player --server http://localhost:8000 schedule-catalog-shuffle STATION_ID
```

Use the admin UI to mark the station public. Hosted audio is stored below
`WEB_RADIO_AUDIO_STORAGE_PATH` (default `./data/audio`). Back up this directory
alongside the database; a database-only backup cannot restore hosted tracks.

Set `WEB_RADIO_ENVIRONMENT=production` and change
`WEB_RADIO_REFRESH_HASH_KEY` before deployment; production startup rejects the
known development secret or insecure cookies. On first startup the
server generates an Ed25519 signing key at `WEB_RADIO_JWT_KEY_PATH`; back up that
file separately and restrict filesystem access to it. TLS is required outside
localhost. Production browser deployments should keep secure cookies enabled and
set an explicit `WEB_RADIO_ALLOWED_ORIGINS` JSON list.

Register the first account in Studio or with `POST /api/v1/auth/register`, save
the recovery key shown once, log in, then create a station. Account recovery uses
that key instead of email. Disable open registration or configure the exact
normalized email whitelist before exposing a private installation publicly.

Create a consistent online SQLite backup without stopping the server:

```powershell
web-radio-backup backups/web-radio-2026-07-18.db
```

The command refuses to overwrite an existing backup. Back up the signing key and
configuration separately. Restore only while the API process is stopped, retain
the replaced database, then run `alembic upgrade head` before restarting.

Run the phase-one test suite with branch coverage:

```powershell
python -m pip install -e ".[test]"
python -m pytest --cov=server.app --cov-report=term-missing
```

## CLI player interface

The installed `web-radio-player` command provides account, station, catalog,
schedule, offline-window, telemetry, and metrics operations. Start with:

```powershell
web-radio-player --help
web-radio-player register owner@example.com
web-radio-player login owner@example.com
web-radio-player station-create "My Radio" --timezone UTC
```

The `play` command auto-detects `mpv` or `ffplay` on `PATH` (preferring `mpv`).
Use `--backend mpv` or `--backend ffplay` to select one explicitly.
For local, non-repeating shuffled playback of a folder, see
[`docs/playback-and-sync.md`](../docs/playback-and-sync.md#play-a-directory-in-smart-random-order).
For the shared server-side 24/7 catalog mode, use `schedule-catalog-shuffle` as
described in [`docs/catalog-and-scheduling.md`](../docs/catalog-and-scheduling.md#smart-247-catalog-shuffle).

Access and refresh tokens are stored in `.web-radio-profile.json`; protect this
file as a credential. Use `--profile` for a different location. Catalog folders
can be published with `catalog-publish`, schedule drafts managed with the
`draft-*` commands, and offline events queued with `event` then uploaded with
`events-sync`. Every command supports `--help`.

Run raw-event retention periodically (for example, daily):

```powershell
web-radio-purge-events
```
