# Web Radio server

The deployed server uses PostgreSQL and is packaged with the application and
Nginx in the root `compose.yaml`. Follow the root [`README.md`](../README.md) to
create a station, upload audio, publish a schedule, and operate backups.

For local API development, provide a PostgreSQL URL, install the package, run
migrations, and start Uvicorn:

```powershell
$env:WEB_RADIO_DATABASE_URL="postgresql+psycopg://web_radio:password@localhost:5432/web_radio"
python -m pip install -e ".[test]"
python -m alembic upgrade head
python -m uvicorn server.app.main:app --reload
```

The public player is `/`, Studio is `/admin`, and interactive API documentation
is `/docs`. Player-side catalog and offline caches remain local SQLite files;
they are not the server database.
