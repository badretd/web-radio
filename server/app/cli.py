import argparse
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .config import get_settings


def backup() -> None:
    parser = argparse.ArgumentParser(description="Create a consistent SQLite backup")
    parser.add_argument("destination", type=Path, help="Backup file path (must not already exist)")
    args = parser.parse_args()
    settings = get_settings()
    if not settings.database_url.startswith("sqlite:///"):
        parser.error("the backup command only supports SQLite")
    source = Path(settings.database_url.removeprefix("sqlite:///"))
    destination = args.destination.resolve()
    if source.resolve() == destination:
        parser.error("destination must differ from the database")
    if destination.exists():
        parser.error("destination already exists")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(source) as source_db, sqlite3.connect(destination) as backup_db:
        source_db.backup(backup_db)
        backup_db.execute(
            "PRAGMA user_version"
        ).fetchone()
    print(f"Backup created: {destination} at {datetime.now(timezone.utc).isoformat()}")
