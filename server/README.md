# Web Radio server

Requires Python 3.10 or newer.

```powershell
python -m venv .venv
.venv\Scripts\pip install -e .
Copy-Item .env.example .env
.venv\Scripts\alembic upgrade head
.venv\Scripts\uvicorn server.app.main:app
```

Change `WEB_RADIO_REFRESH_HASH_KEY` before deployment. On first startup the
server generates an Ed25519 signing key at `WEB_RADIO_JWT_KEY_PATH`; back up that
file separately and restrict filesystem access to it. TLS is required outside
localhost. Production browser deployments should keep secure cookies enabled and
set an explicit `WEB_RADIO_ALLOWED_ORIGINS` JSON list.

Register the first account with `POST /api/v1/auth/register`, log in, then create
a station. Registration is intentionally basic for the private first phase and
should be disabled or replaced with an operator-controlled enrollment policy
before exposing the service publicly.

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
