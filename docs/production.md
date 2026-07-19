# Production operations

Web Radio deploys as PostgreSQL, the FastAPI application, and an Nginx reverse
proxy using Docker Compose. Nginx publishes port 80, while the API and database
remain on the private Compose network. Persist and back up both named volumes.
Set unique database and refresh-token secrets before startup.

## Backups and recovery

Run `scripts\backup.ps1` (or `web-radio-backup` in the app container) daily and
back up the app-data volume containing audio and both signing keys,
configuration, and database as one recovery set. Encrypt off-site copies. Once
per release, restore a copy on an isolated host, run `alembic upgrade head`, and
verify `/health/ready`, login, catalog access, and a ranged audio request.

## Monitoring

Probe `/health/live` and `/health/ready`. Alert on repeated 5xx responses, high
request latency, low disk space, failed backups, and audio errors. Retain logs
with request IDs but do not place credentials, invitation tokens, or recovery
keys in logs. Run `web-radio-purge-events` daily.

## Release and rollback

Back up before every upgrade. Build an immutable image, run tests and migrations
against a restored database copy, deploy, then perform the listening smoke test.
Rollback application code only when the database migration is backward
compatible; otherwise restore the complete pre-release recovery set.

For multiple application nodes or materially larger audiences, migrate to
PostgreSQL and object storage before scaling horizontally.
