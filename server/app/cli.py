import argparse
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from .config import get_settings


def purge_events() -> None:
    from sqlalchemy import delete, select
    from .db import SessionLocal
    from .models import AuditEvent, PlaybackEvent, Station, utcnow
    parser = argparse.ArgumentParser(description="Purge playback events past station retention")
    parser.parse_args()
    deleted = 0
    with SessionLocal() as db:
        for station in db.scalars(select(Station)).all():
            cutoff = utcnow() - __import__("datetime").timedelta(days=station.retention_days)
            result = db.execute(delete(PlaybackEvent).where(
                PlaybackEvent.station_id == station.id, PlaybackEvent.received_at < cutoff))
            count = result.rowcount or 0
            deleted += count
            if count:
                db.add(AuditEvent(station_id=station.id, actor_user_id=None, action="telemetry.purged",
                    target_type="retention", target_id=None, details={"deleted_count": count}))
        db.commit()
    print(f"Purged {deleted} playback events")


def backup() -> None:
    parser = argparse.ArgumentParser(description="Create a PostgreSQL custom-format backup")
    parser.add_argument("destination", type=Path, help="Backup file path (must not already exist)")
    args = parser.parse_args()
    settings = get_settings()
    if not settings.database_url.startswith(("postgresql://", "postgresql+psycopg://")):
        parser.error("the backup command requires PostgreSQL")
    destination = args.destination.resolve()
    if destination.exists():
        parser.error("destination already exists")
    destination.parent.mkdir(parents=True, exist_ok=True)
    database_url = settings.database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    try:
        subprocess.run(["pg_dump", "--dbname", database_url, "--format=custom",
                        "--file", str(destination)], check=True)
    except FileNotFoundError:
        parser.error("pg_dump was not found; install PostgreSQL client tools")
    except subprocess.CalledProcessError as error:
        destination.unlink(missing_ok=True)
        parser.error(f"pg_dump failed with exit code {error.returncode}")
    print(f"Backup created: {destination} at {datetime.now(timezone.utc).isoformat()}")
