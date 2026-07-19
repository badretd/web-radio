# Web Radio

A self-hosted, synchronized web radio with a public browser player and a private
Studio for uploading music, publishing schedules, and viewing listening metrics.
The deployment uses PostgreSQL, stores hosted audio in a persistent volume, and
publishes the site through Nginx on port 80.

## Start your own station

You need a server with Docker Engine and Docker Compose, a public IP address, and
permission to stream every audio file you upload. Open inbound TCP port 80 in the
server firewall or cloud security group.

Clone the project and create the deployment configuration:

```bash
git clone YOUR_REPOSITORY_URL web-radio
cd web-radio
cp .env.example .env
```

Edit `.env`. At minimum, replace these values with long, URL-safe random values
(letters and numbers are safest for the database password):

```dotenv
POSTGRES_PASSWORD=replace-with-a-long-url-safe-database-password
WEB_RADIO_REFRESH_HASH_KEY=replace-with-a-different-long-random-secret
```

Start the complete stack:

```bash
docker compose up -d --build
docker compose ps
```

The public player is now available without a port suffix:

```text
http://YOUR_SERVER_IP/
```

Studio is available at:

```text
http://YOUR_SERVER_IP/admin
```

### 1. Create the owner account

Open Studio, enter an email and a password of at least 12 characters, and choose
**Create account**. Save the recovery key immediately in a password manager; it
is shown once and replaces email-based password recovery. Then sign in.

For a private deployment, set `WEB_RADIO_REGISTRATION_OPEN=false` after creating
the owner and restart the app with `docker compose up -d`.

### 2. Create and configure the station

Choose **New station**, enter its name, then open **Settings**:

- Choose a short URL slug, such as `night-drive`.
- Set the station's IANA timezone, such as `Europe/London`.
- Enable **Public browser player** so anonymous listeners can tune in.
- Enable **Continuous catalog shuffle** for an automatic 24/7 station, or build
  a manual schedule in the Schedule section.

### 3. Upload music

Open **Catalog**, confirm that you have the rights to host and publicly play the
files, and select an audio folder. Keep Studio open until upload and processing
finish. Supported formats include MP3, AAC/M4A, FLAC, Ogg/Opus, and WAV.

Large libraries can also be uploaded from the CLI installed from this project:

```bash
web-radio-player --server http://YOUR_SERVER_IP login owner@example.com
web-radio-player --server http://YOUR_SERVER_IP upload-directory STATION_SLUG /path/to/music --rights-confirmed
```

### 4. Put the station on air

For the fastest setup, enable **Continuous catalog shuffle** in Settings. For a
curated station, open **Schedule**, add tracks, choose the UTC start time, save
the draft, and publish it. The public player follows the absolute station
timeline, so every listener hears approximately the same position.

Share this URL; the player remembers the selected station:

```text
http://YOUR_SERVER_IP/?station=night-drive
```

## Operations

View service health and logs:

```bash
docker compose ps
docker compose logs -f app
curl http://YOUR_SERVER_IP/health/ready
```

Create a PostgreSQL backup and copy the application-data volume separately so
audio and signing keys are recoverable:

```bash
mkdir -p backups
docker compose exec -T db pg_dump -U web_radio -d web_radio -Fc > backups/web-radio.dump
docker run --rm -v web-radio_app-data:/source:ro -v "$PWD/backups:/backup" alpine \
  tar -czf /backup/web-radio-app-data.tgz -C /source .
```

Upgrade the application with a backup already completed:

```bash
git pull
docker compose up -d --build
```

Database migrations run automatically when the application container starts.
Raw listening-event retention should be run periodically:

```bash
docker compose exec app web-radio-purge-events
```

An existing SQLite deployment is not imported automatically. Before switching,
retain the SQLite database, audio directory, and signing keys as a complete
backup. Start PostgreSQL as a separate migration rehearsal and validate account,
schedule, and playback data before directing users to the new stack. Do not run
the new empty PostgreSQL deployment over the only copy of an existing station.

## HTTPS and domains

The included Nginx configuration intentionally provides direct IP access on
port 80. Before exposing owner/admin accounts on the public internet, attach a
domain and TLS certificate, set `WEB_RADIO_ENVIRONMENT=production`, enable secure
cookies, and terminate HTTPS at the reverse proxy. Public listening itself does
not require an account.

## Persistent data

- `postgres-data`: PostgreSQL accounts, stations, catalogs, schedules, and metrics.
- `app-data`: uploaded audio plus JWT and offline-signing keys.

Deleting these volumes deletes the station. `docker compose down` preserves
them; `docker compose down -v` permanently removes them.

## Development and tests

Tests use isolated temporary SQLite databases for speed; deployed server data is
PostgreSQL. Run the suite with:

```bash
python -m pip install -e ".[test]"
python -m pytest
```

Detailed architecture, API, privacy, and licensing notes are in [`docs`](docs/README.md).
