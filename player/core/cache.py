from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .catalog import ScanRecord


@dataclass(frozen=True)
class ReconciliationResult:
    matched: int
    missing: int
    mismatched: int
    ignored: int
    mappings: dict[str, str]
    missing_asset_ids: list[str]
    mismatched_asset_ids: list[str]


class PlayerCache:
    def __init__(self, path: str | Path):
        self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS manifests (
                station_id TEXT NOT NULL, version INTEGER NOT NULL, generated_at TEXT NOT NULL,
                payload TEXT NOT NULL, PRIMARY KEY(station_id, version)
            );
            CREATE TABLE IF NOT EXISTS mappings (
                station_id TEXT NOT NULL, asset_id TEXT NOT NULL, path TEXT NOT NULL, sha256 TEXT NOT NULL,
                PRIMARY KEY(station_id, asset_id)
            );
        """)

    def store_manifest(self, manifest: dict) -> None:
        self.connection.execute(
            "INSERT OR IGNORE INTO manifests(station_id, version, generated_at, payload) VALUES (?, ?, ?, ?)",
            (str(manifest["station_id"]), int(manifest["version"]), str(manifest["generated_at"]),
             json.dumps(manifest, sort_keys=True, separators=(",", ":"))),
        )
        self.connection.commit()

    def latest_manifest(self, station_id: str) -> dict | None:
        row = self.connection.execute(
            "SELECT payload FROM manifests WHERE station_id=? ORDER BY version DESC LIMIT 1", (station_id,)
        ).fetchone()
        return json.loads(row["payload"]) if row else None

    def reconcile(self, station_id: str, records: Iterable[ScanRecord], manifest: dict | None = None) -> ReconciliationResult:
        manifest = manifest or self.latest_manifest(station_id)
        if manifest is None:
            raise ValueError("No cached manifest exists for this station")
        records = list(records)
        by_hash: dict[str, list[ScanRecord]] = {}
        by_path = {record.path: record for record in records}
        for record in records:
            by_hash.setdefault(record.sha256, []).append(record)
        for matches in by_hash.values():
            matches.sort(key=lambda record: record.path.casefold())
        old = {row["asset_id"]: row for row in self.connection.execute(
            "SELECT asset_id, path, sha256 FROM mappings WHERE station_id=?", (station_id,)
        )}
        mappings: dict[str, str] = {}
        missing: list[str] = []
        mismatched: list[str] = []
        used_paths: set[str] = set()
        active = [asset for asset in manifest["assets"] if asset.get("status") == "available"]
        for asset in active:
            asset_id, expected = str(asset["asset_id"]), asset["sha256"]
            matches = by_hash.get(expected, [])
            if matches:
                chosen = matches[0]
                mappings[asset_id] = chosen.path
                used_paths.add(chosen.path)
            elif asset_id in old and old[asset_id]["path"] in by_path:
                mismatched.append(asset_id)
            else:
                missing.append(asset_id)
        self.connection.execute("DELETE FROM mappings WHERE station_id=?", (station_id,))
        self.connection.executemany(
            "INSERT INTO mappings(station_id, asset_id, path, sha256) VALUES (?, ?, ?, ?)",
            [(station_id, asset_id, path, next(a["sha256"] for a in active if str(a["asset_id"]) == asset_id))
             for asset_id, path in mappings.items()],
        )
        self.connection.commit()
        ignored = sum(1 for record in records if record.path not in used_paths)
        return ReconciliationResult(len(mappings), len(missing), len(mismatched), ignored,
                                    mappings, missing, mismatched)

    def close(self) -> None:
        self.connection.close()
