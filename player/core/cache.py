from __future__ import annotations

import json
import sqlite3
import uuid
import jwt
from datetime import datetime, timezone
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
            CREATE TABLE IF NOT EXISTS offline_bundles (
                station_id TEXT NOT NULL, revision_id TEXT NOT NULL, allowed_from TEXT NOT NULL,
                allowed_to TEXT NOT NULL, payload TEXT NOT NULL, entitlement TEXT NOT NULL,
                PRIMARY KEY(station_id, revision_id, allowed_from, allowed_to)
            );
            CREATE TABLE IF NOT EXISTS pending_events (
                id TEXT PRIMARY KEY, playback_session_id TEXT NOT NULL, sequence INTEGER NOT NULL,
                payload TEXT NOT NULL, created_at TEXT NOT NULL, uploaded_at TEXT,
                UNIQUE(playback_session_id, sequence)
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

    def asset_mappings(self, station_id: str) -> dict[str, str]:
        return {row["asset_id"]: row["path"] for row in self.connection.execute(
            "SELECT asset_id, path FROM mappings WHERE station_id=?", (station_id,))}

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

    def store_offline_bundle(self, schedule: dict, manifest: dict, entitlement: dict) -> dict:
        claims = jwt.decode(entitlement["entitlement"], entitlement["public_key"], algorithms=["EdDSA"],
                            issuer=entitlement["issuer"], audience="web-radio-offline")
        station_id = str(schedule["station_id"])
        revision_id = str(schedule["revision_id"])
        if claims.get("station_id") != station_id or claims.get("revision_id") != revision_id:
            raise ValueError("Offline entitlement does not match the schedule")
        mapped = {row["asset_id"]: row["path"] for row in self.connection.execute(
            "SELECT asset_id, path FROM mappings WHERE station_id=?", (station_id,))}
        required = {str(item["asset_id"]) for item in schedule["items"]}
        missing = sorted(asset_id for asset_id in required
                         if asset_id not in mapped or not Path(mapped[asset_id]).is_file())
        if missing:
            raise ValueError(f"Offline window is not ready; missing assets: {', '.join(missing)}")
        payload = {"schedule": schedule, "manifest": manifest, "claims": claims,
                   "public_key": entitlement["public_key"], "issuer": entitlement["issuer"],
                   "availability": {asset_id: mapped[asset_id] for asset_id in required}}
        self.connection.execute(
            "INSERT OR REPLACE INTO offline_bundles VALUES (?, ?, ?, ?, ?, ?)",
            (station_id, revision_id, entitlement["allowed_from"], entitlement["allowed_to"],
             json.dumps(payload, sort_keys=True, separators=(",", ":")), entitlement["entitlement"]),
        )
        self.connection.commit()
        return {"ready": True, "asset_count": len(required), "revision_id": revision_id}

    def offline_bundle(self, station_id: str, at: datetime | None = None) -> dict | None:
        at = (at or datetime.now(timezone.utc)).isoformat()
        row = self.connection.execute(
            "SELECT payload, entitlement, allowed_from, allowed_to FROM offline_bundles "
            "WHERE station_id=? AND allowed_from<=? AND allowed_to>=? ORDER BY allowed_to DESC LIMIT 1",
            (station_id, at, at),
        ).fetchone()
        if row is None:
            return None
        payload = json.loads(row["payload"])
        try:
            claims = jwt.decode(row["entitlement"], payload["public_key"], algorithms=["EdDSA"],
                                issuer=payload["issuer"], audience="web-radio-offline")
        except jwt.PyJWTError:
            return None
        if not (claims["allowed_from"] <= at <= claims["allowed_to"]):
            return None
        return {**payload, "entitlement": row["entitlement"],
                "allowed_from": row["allowed_from"], "allowed_to": row["allowed_to"]}

    def enqueue_event(self, playback_session_id: str, sequence: int, event: dict) -> str:
        event_id = str(event.get("id") or uuid.uuid4())
        payload = {**event, "id": event_id, "sequence": sequence}
        self.connection.execute(
            "INSERT OR IGNORE INTO pending_events VALUES (?, ?, ?, ?, ?, NULL)",
            (event_id, playback_session_id, sequence, json.dumps(payload, sort_keys=True),
             datetime.now(timezone.utc).isoformat()),
        )
        self.connection.commit()
        return event_id

    def pending_event_batches(self, limit: int = 500) -> list[dict]:
        rows = self.connection.execute(
            "SELECT id, playback_session_id, payload FROM pending_events WHERE uploaded_at IS NULL "
            "ORDER BY created_at, sequence LIMIT ?", (limit,)).fetchall()
        grouped: dict[str, list[dict]] = {}
        for row in rows:
            grouped.setdefault(row["playback_session_id"], []).append(json.loads(row["payload"]))
        return [{"playback_session_id": key, "events": value} for key, value in grouped.items()]

    def mark_events_uploaded(self, event_ids: Iterable[str]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        self.connection.executemany("UPDATE pending_events SET uploaded_at=? WHERE id=?",
                                    [(now, str(event_id)) for event_id in event_ids])
        self.connection.commit()

    def close(self) -> None:
        self.connection.close()
