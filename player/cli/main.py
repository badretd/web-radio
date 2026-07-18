from __future__ import annotations

import argparse
import getpass
import json
import sys
import time
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from player.core.cache import PlayerCache
from player.core.catalog import scan_roots
from player.core.audio import LocalAudioAdapter, MpvBackend
from player.core.sync import SynchronizedClock, Timeline
from .client import ApiClient, ClientError


def output(value) -> None:
    print(json.dumps(value, indent=2, default=str))


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="web-radio-player")
    root.add_argument("--server", default="http://127.0.0.1:8000")
    root.add_argument("--profile", default=".web-radio-profile.json")
    commands = root.add_subparsers(dest="command", required=True)
    register = commands.add_parser("register"); register.add_argument("email"); register.add_argument("--password")
    login = commands.add_parser("login"); login.add_argument("email"); login.add_argument("--password"); login.add_argument("--device", default="CLI player")
    commands.add_parser("me")
    station = commands.add_parser("station-create"); station.add_argument("name"); station.add_argument("--timezone", default="UTC")
    scan = commands.add_parser("scan", help="scan folders and emit a server import payload")
    scan.add_argument("roots", nargs="+"); scan.add_argument("--scan-cache", default=".web-radio-scan.sqlite3")
    scan.add_argument("--full-rehash", action="store_true"); scan.add_argument("--include-all", action="store_true")
    reconcile = commands.add_parser("reconcile", help="map scanned files to a downloaded manifest")
    reconcile.add_argument("manifest"); reconcile.add_argument("roots", nargs="+")
    reconcile.add_argument("--scan-cache", default=".web-radio-scan.sqlite3"); reconcile.add_argument("--player-cache", default=".web-radio-player.sqlite3")
    reconcile.add_argument("--full-rehash", action="store_true")
    cat = commands.add_parser("catalog-publish"); cat.add_argument("station_id"); cat.add_argument("roots", nargs="+"); cat.add_argument("--scan-cache", default=".web-radio-scan.sqlite3")
    manifest = commands.add_parser("manifest"); manifest.add_argument("station_id"); manifest.add_argument("--output")
    get_draft = commands.add_parser("draft-get"); get_draft.add_argument("station_id")
    put_draft = commands.add_parser("draft-put"); put_draft.add_argument("station_id"); put_draft.add_argument("file"); put_draft.add_argument("--etag", required=True)
    for name in ("draft-validate", "schedule-publish"):
        item = commands.add_parser(name); item.add_argument("station_id")
    schedule = commands.add_parser("schedule-get"); schedule.add_argument("station_id"); schedule.add_argument("--from-time"); schedule.add_argument("--to-time"); schedule.add_argument("--output")
    offline = commands.add_parser("offline-download"); offline.add_argument("station_id"); offline.add_argument("--from-time", required=True); offline.add_argument("--to-time", required=True); offline.add_argument("--player-cache", default=".web-radio-player.sqlite3")
    start = commands.add_parser("session-start"); start.add_argument("station_id"); start.add_argument("--app-version", default="0.1.0")
    event = commands.add_parser("event"); event.add_argument("session_id"); event.add_argument("event_type"); event.add_argument("sequence", type=int); event.add_argument("--position-ms", type=int); event.add_argument("--player-cache", default=".web-radio-player.sqlite3")
    sync = commands.add_parser("events-sync"); sync.add_argument("--player-cache", default=".web-radio-player.sqlite3")
    end = commands.add_parser("session-end"); end.add_argument("session_id")
    metrics = commands.add_parser("metrics"); metrics.add_argument("station_id"); metrics.add_argument("--mine", action="store_true")
    play = commands.add_parser("play"); play.add_argument("station_id"); play.add_argument("--player-cache", default=".web-radio-player.sqlite3"); play.add_argument("--offline", action="store_true")
    return root


def main() -> None:
    args = parser().parse_args()
    if args.command in {"scan", "reconcile"}:
        records = scan_roots(args.roots, args.scan_cache, full_rehash=args.full_rehash,
                             include_all=getattr(args, "include_all", False))
        if args.command == "scan":
            output({"assets": [record.import_item() for record in records]}); return
        manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
        cache = PlayerCache(args.player_cache)
        try:
            cache.store_manifest(manifest); output(asdict(cache.reconcile(str(manifest["station_id"]), records, manifest)))
        finally: cache.close()
        return
    client = ApiClient(args.server, args.profile)
    try:
        if args.command == "register":
            output(client.request("POST", "/auth/register", {"email": args.email, "password": args.password or getpass.getpass()})[0])
        elif args.command == "login":
            tokens, _ = client.request("POST", "/auth/login", {"email": args.email, "password": args.password or getpass.getpass(), "device_label": args.device, "platform": sys.platform})
            client.save_tokens(tokens); output({"logged_in": True})
        elif args.command == "me": output(client.request("GET", "/me")[0])
        elif args.command == "station-create": output(client.request("POST", "/stations", {"name": args.name, "timezone": args.timezone})[0])
        elif args.command == "catalog-publish":
            records = scan_roots(args.roots, args.scan_cache); output(client.request("POST", f"/stations/{args.station_id}/catalog/imports:publish", {"assets": [r.import_item() for r in records]})[0])
        elif args.command == "manifest":
            value, _ = client.request("GET", f"/stations/{args.station_id}/catalog/manifest")
            if args.output: Path(args.output).write_text(json.dumps(value, indent=2), encoding="utf-8")
            output(value)
        elif args.command == "draft-get":
            value, headers = client.request("GET", f"/stations/{args.station_id}/schedule/draft"); output({"etag": headers.get("ETag"), "draft": value})
        elif args.command == "draft-put": output(client.request("PUT", f"/stations/{args.station_id}/schedule/draft", json.loads(Path(args.file).read_text()), {"If-Match": args.etag})[0])
        elif args.command == "draft-validate": output(client.request("POST", f"/stations/{args.station_id}/schedule/draft:validate")[0])
        elif args.command == "schedule-publish": output(client.request("POST", f"/stations/{args.station_id}/schedule/draft:publish", {})[0])
        elif args.command == "schedule-get":
            start = args.from_time or datetime.now(timezone.utc).isoformat(); end = args.to_time or (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
            value, _ = client.request("GET", f"/stations/{args.station_id}/schedule", query={"from": start, "to": end})
            if args.output: Path(args.output).write_text(json.dumps(value, indent=2), encoding="utf-8")
            output(value)
        elif args.command == "offline-download": offline_download(client, args)
        elif args.command == "session-start": output(client.request("POST", f"/stations/{args.station_id}/playback-sessions", {"app_version": args.app_version})[0])
        elif args.command == "event": queue_event(args)
        elif args.command == "events-sync": sync_events(client, args.player_cache)
        elif args.command == "session-end": output(client.request("PATCH", f"/playback-sessions/{args.session_id}", {})[0])
        elif args.command == "metrics": output(client.request("GET", f"/stations/{args.station_id}/metrics" + ("/me" if args.mine else ""))[0])
        elif args.command == "play": play_station(client, args)
    except (ClientError, OSError, ValueError) as error:
        parser().error(str(error))


def offline_download(client, args) -> None:
    schedule, _ = client.request("GET", f"/stations/{args.station_id}/schedule", query={"from": args.from_time, "to": args.to_time})
    manifest, _ = client.request("GET", f"/stations/{args.station_id}/catalog/manifest")
    entitlement, _ = client.request("POST", f"/stations/{args.station_id}/offline-entitlements", {"revision_id": schedule["revision_id"], "allowed_from": args.from_time, "allowed_to": args.to_time})
    cache = PlayerCache(args.player_cache)
    try: output(cache.store_offline_bundle(schedule, manifest, entitlement))
    finally: cache.close()


def queue_event(args) -> None:
    cache = PlayerCache(args.player_cache)
    try:
        event_id = cache.enqueue_event(args.session_id, args.sequence, {"event_type": args.event_type,
            "client_time": datetime.now(timezone.utc).isoformat(), "position_ms": args.position_ms, "details": {}})
        output({"queued": event_id})
    finally: cache.close()


def sync_events(client, path) -> None:
    cache = PlayerCache(path); accepted = 0
    try:
        for batch in cache.pending_event_batches():
            result, _ = client.request("POST", f"/playback-sessions/{batch['playback_session_id']}/events:batch", {"events": batch["events"]})
            done = [item["id"] for item in result["results"] if item["status"] in {"accepted", "duplicate"}]
            cache.mark_events_uploaded(done); accepted += len(done)
        output({"uploaded": accepted})
    finally: cache.close()


def play_station(client, args) -> None:
    cache = PlayerCache(args.player_cache)
    backend = MpvBackend()
    try:
        if args.offline:
            bundle = cache.offline_bundle(args.station_id)
            if bundle is None: raise ValueError("No downloaded offline window covers the current time")
            schedule, mappings = bundle["schedule"], bundle["availability"]
            now = lambda: datetime.now(timezone.utc)
        else:
            clock = SynchronizedClock(lambda: datetime.now(timezone.utc), time.monotonic)
            clock.sample(lambda: datetime.fromisoformat(client.request("GET", "/time")[0]["server_time"]))
            current = clock.now()
            schedule, _ = client.request("GET", f"/stations/{args.station_id}/schedule",
                query={"from": (current - timedelta(hours=1)).isoformat(), "to": (current + timedelta(days=1)).isoformat()})
            mappings, now = cache.asset_mappings(args.station_id), clock.now
        timeline = Timeline(schedule)
        print(f"Playing station {args.station_id}, revision {timeline.revision}. Press Ctrl+C to stop.")
        adapter = LocalAudioAdapter(backend, mappings, lambda error: output(error))
        while True:
            target = timeline.target(now())
            adapter.apply(target)
            if target.until is None: time.sleep(5)
            else:
                while now() < target.until: time.sleep(min(.25, max(.01, (target.until - now()).total_seconds())))
            if not args.offline:
                current = now()
                try:
                    candidate, _ = client.request("GET", f"/stations/{args.station_id}/schedule",
                        query={"from": current.isoformat(), "to": (current + timedelta(days=1)).isoformat()})
                    if candidate["revision"] > timeline.revision: timeline = Timeline(candidate)
                except ClientError: pass
    except KeyboardInterrupt:
        pass
    finally:
        backend.silence(); cache.close()


if __name__ == "__main__": main()
