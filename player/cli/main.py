from __future__ import annotations

import argparse
import getpass
import json
import sys
import time
import uuid
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from player.core.cache import PlayerCache
from player.core.catalog import AUDIO_EXTENSIONS, scan_roots
from player.core.audio import (LocalAudioAdapter, ShuffleCycle, create_audio_backend,
                               directory_audio_files)
from player.core.sync import SynchronizedClock, Timeline, parse_utc
from player.core.display import TerminalVisualizer
from .client import ApiClient, ClientError


def output(value) -> None:
    print(json.dumps(value, indent=2, default=str))


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="web-radio-player",
        description="Manage and play synchronized Web Radio stations.",
    )
    root.add_argument("--server", default="http://127.0.0.1:8000",
                      help="Web Radio server URL (default: %(default)s)")
    root.add_argument("--profile", default=".web-radio-profile.json",
                      help="path to the login profile (default: %(default)s)")
    commands = root.add_subparsers(dest="command", required=True, metavar="COMMAND")
    register = commands.add_parser("register", help="register an account"); register.add_argument("email"); register.add_argument("--password")
    login = commands.add_parser("login", help="log in and save a local profile"); login.add_argument("email"); login.add_argument("--password"); login.add_argument("--device", default="CLI player")
    commands.add_parser("me", help="show the current account")
    station = commands.add_parser("station-create", help="create a station"); station.add_argument("name"); station.add_argument("--timezone", default="UTC")
    station.add_argument("--slug")
    station = commands.add_parser("station-list", help="list accessible stations")
    invitation = commands.add_parser("invitation-accept", help="accept a station invitation")
    invitation.add_argument("token", help="invitation token or invitation URL")
    station = commands.add_parser("station-update", help="update a station"); station.add_argument("station_id"); station.add_argument("--name"); station.add_argument("--slug"); station.add_argument("--timezone")
    station = commands.add_parser("station-delete", help="delete an empty station"); station.add_argument("station_id")
    scan = commands.add_parser("scan", help="scan folders and emit a server import payload")
    scan.add_argument("roots", nargs="+"); scan.add_argument("--scan-cache", default=".web-radio-scan.sqlite3")
    scan.add_argument("--full-rehash", action="store_true"); scan.add_argument("--include-all", action="store_true")
    reconcile = commands.add_parser("reconcile", help="map local files to a downloaded manifest")
    reconcile.add_argument("manifest"); reconcile.add_argument("roots", nargs="+")
    reconcile.add_argument("--scan-cache", default=".web-radio-scan.sqlite3"); reconcile.add_argument("--player-cache", default=".web-radio-player.sqlite3")
    reconcile.add_argument("--full-rehash", action="store_true")
    cat = commands.add_parser("catalog-publish", help="scan and publish a station catalog"); cat.add_argument("station_id"); cat.add_argument("roots", nargs="+"); cat.add_argument("--scan-cache", default=".web-radio-scan.sqlite3")
    upload = commands.add_parser("upload-directory", help="upload an audio directory to server storage")
    upload.add_argument("station_id"); upload.add_argument("directory")
    upload.add_argument("--rights-confirmed", action="store_true", required=True,
                        help="confirm you have rights to host and publicly play these files")
    manifest = commands.add_parser("manifest", help="download a station catalog manifest"); manifest.add_argument("station_id"); manifest.add_argument("--output")
    get_draft = commands.add_parser("draft-get", help="download a schedule draft"); get_draft.add_argument("station_id")
    put_draft = commands.add_parser("draft-put", help="replace a schedule draft"); put_draft.add_argument("station_id"); put_draft.add_argument("file"); put_draft.add_argument("--etag", required=True)
    item = commands.add_parser("draft-validate", help="validate a schedule draft"); item.add_argument("station_id")
    item = commands.add_parser("schedule-publish", help="publish a schedule draft"); item.add_argument("station_id")
    shuffle = commands.add_parser("schedule-catalog-shuffle", help="enable smart 24/7 catalog shuffle")
    shuffle.add_argument("station_id"); shuffle.add_argument("--days", type=int, default=7)
    shuffle.add_argument("--starts-at"); shuffle.add_argument("--seed")
    schedule = commands.add_parser("schedule-get", help="download a published schedule"); schedule.add_argument("station_id"); schedule.add_argument("--from-time"); schedule.add_argument("--to-time"); schedule.add_argument("--output")
    offline = commands.add_parser("offline-download", help="download a schedule window for offline playback"); offline.add_argument("station_id"); offline.add_argument("--from-time", required=True); offline.add_argument("--to-time", required=True); offline.add_argument("--player-cache", default=".web-radio-player.sqlite3")
    start = commands.add_parser("session-start", help="start a playback telemetry session"); start.add_argument("station_id"); start.add_argument("--app-version", default="0.1.0")
    event = commands.add_parser("event", help="queue a playback telemetry event"); event.add_argument("session_id"); event.add_argument("event_type"); event.add_argument("sequence", type=int); event.add_argument("--position-ms", type=int); event.add_argument("--player-cache", default=".web-radio-player.sqlite3")
    sync = commands.add_parser("events-sync", help="upload queued playback events"); sync.add_argument("--player-cache", default=".web-radio-player.sqlite3")
    end = commands.add_parser("session-end", help="end a playback telemetry session"); end.add_argument("session_id")
    metrics = commands.add_parser("metrics", help="show station playback metrics"); metrics.add_argument("station_id"); metrics.add_argument("--mine", action="store_true")
    play = commands.add_parser("play", help="play a synchronized station"); play.add_argument("station_id"); play.add_argument("--player-cache", default=".web-radio-player.sqlite3"); play.add_argument("--offline", action="store_true")
    play.add_argument("--root", action="append", dest="roots",
                      help="local catalog folder to scan and reconcile (repeatable)")
    play.add_argument("--scan-cache", default=".web-radio-scan.sqlite3")
    play.add_argument("--backend", choices=("auto", "mpv", "ffplay"), default="auto",
                      help="audio player to use (default: auto-detect mpv, then ffplay)")
    play.add_argument("--display", choices=("compact", "visualizer", "none"), default="compact",
                      help="player display mode (default: %(default)s)")
    play.add_argument("--visualizer", action="store_const", const="visualizer", dest="display",
                      help="shortcut for --display visualizer")
    play.add_argument("--visualizer-bands", type=int, choices=(8, 16, 24, 32), default=16,
                      help="number of spectrum bands (default: %(default)s)")
    play.add_argument("--visualizer-fps", type=int, choices=(5, 10, 15, 20), default=10,
                      help="visualizer refresh rate (default: %(default)s)")
    play.add_argument("--visualizer-style", choices=("blocks", "ascii"), default="blocks",
                      help="bar rendering style (default: %(default)s)")
    directory = commands.add_parser(
        "play-directory", help="play all audio files in a directory without repeats")
    directory.add_argument("directory")
    directory.add_argument("--once", action="store_true",
                           help="stop after every file has played once")
    directory.add_argument("--backend", choices=("auto", "mpv", "ffplay"), default="auto",
                           help="audio player to use (default: auto-detect mpv, then ffplay)")
    return root


def main() -> None:
    args = parser().parse_args()
    if args.command == "play-directory":
        play_directory(args)
        return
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
        if hasattr(args, "station_id"):
            try: uuid.UUID(args.station_id)
            except ValueError:
                resolved, _ = client.request("GET", f"/stations/by-slug/{args.station_id}")
                args.station_id = resolved["id"]
        if args.command == "register":
            output(client.request("POST", "/auth/register", {"email": args.email, "password": args.password or getpass.getpass()})[0])
        elif args.command == "login":
            tokens, _ = client.request("POST", "/auth/login", {"email": args.email, "password": args.password or getpass.getpass(), "device_label": args.device, "platform": sys.platform})
            client.save_tokens(tokens); output({"logged_in": True})
        elif args.command == "me": output(client.request("GET", "/me")[0])
        elif args.command == "station-create":
            body = {"name": args.name, "timezone": args.timezone}
            if args.slug: body["slug"] = args.slug
            output(client.request("POST", "/stations", body)[0])
        elif args.command == "station-list": output(client.request("GET", "/stations")[0])
        elif args.command == "invitation-accept":
            token = args.token
            if "://" in token:
                from urllib.parse import parse_qs, urlparse
                token = parse_qs(urlparse(token).query).get("invite", [""])[0]
            if not token:
                raise ValueError("The invitation URL does not contain an invite token")
            output(client.request("POST", "/invitations/accept", {"token": token})[0])
        elif args.command == "station-update":
            body = {key: getattr(args, key) for key in ("name", "slug", "timezone") if getattr(args, key)}
            output(client.request("PATCH", f"/stations/{args.station_id}", body)[0])
        elif args.command == "station-delete": output({"deleted": client.request("DELETE", f"/stations/{args.station_id}")[0] is None})
        elif args.command == "catalog-publish":
            records = scan_roots(args.roots, args.scan_cache); output(client.request("POST", f"/stations/{args.station_id}/catalog/imports:publish", {"assets": [r.import_item() for r in records]})[0])
        elif args.command == "upload-directory":
            directory = Path(args.directory).expanduser()
            if not directory.is_dir(): raise ValueError(f"Not a directory: {directory}")
            files = sorted((path for path in directory.rglob("*")
                            if path.is_file() and path.suffix.lower() in AUDIO_EXTENSIONS),
                           key=lambda path: str(path).casefold())
            if not files: raise ValueError("No supported audio files found")
            output(client.upload_files(f"/stations/{args.station_id}/catalog/uploads:publish", files,
                                       {"rights_declared": "true"})[0])
        elif args.command == "manifest":
            value, _ = client.request("GET", f"/stations/{args.station_id}/catalog/manifest")
            if args.output: Path(args.output).write_text(json.dumps(value, indent=2), encoding="utf-8")
            output(value)
        elif args.command == "draft-get":
            value, headers = client.request("GET", f"/stations/{args.station_id}/schedule/draft"); output({"etag": headers.get("ETag"), "draft": value})
        elif args.command == "draft-put": output(client.request("PUT", f"/stations/{args.station_id}/schedule/draft", json.loads(Path(args.file).read_text()), {"If-Match": args.etag})[0])
        elif args.command == "draft-validate": output(client.request("POST", f"/stations/{args.station_id}/schedule/draft:validate")[0])
        elif args.command == "schedule-publish": output(client.request("POST", f"/stations/{args.station_id}/schedule/draft:publish", {})[0])
        elif args.command == "schedule-catalog-shuffle":
            body = {"enabled": True, "horizon_days": args.days}
            if args.starts_at: body["starts_at"] = args.starts_at
            if args.seed: body["seed"] = args.seed
            output(client.request("PUT", f"/stations/{args.station_id}/schedule/catalog-shuffle", body)[0])
        elif args.command == "schedule-get":
            start = args.from_time or datetime.now(timezone.utc).isoformat(); end = args.to_time or (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
            value, _ = client.request("GET", f"/stations/{args.station_id}/schedule", query={"from": start, "to": end})
            if args.output: Path(args.output).write_text(json.dumps(value, indent=2), encoding="utf-8")
            output(value)
        elif args.command == "offline-download": offline_download(client, args)
        elif args.command == "session-start": output(client.request("POST", f"/stations/{args.station_id}/playback-sessions", {"app_version": args.app_version, "client_type": "cli"})[0])
        elif args.command == "event": queue_event(args)
        elif args.command == "events-sync": sync_events(client, args.player_cache)
        elif args.command == "session-end": output(client.request("PATCH", f"/playback-sessions/{args.session_id}", {})[0])
        elif args.command == "metrics": output(client.request("GET", f"/stations/{args.station_id}/metrics" + ("/me" if args.mine else ""))[0])
        elif args.command == "play": play_station(client, args)
    except (ClientError, OSError, RuntimeError, ValueError) as error:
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
    backend = None
    display = None
    telemetry_session = None
    telemetry_sequence = 0
    telemetry_last_sent = 0.0
    telemetry_asset = None
    try:
        if args.offline:
            bundle = cache.offline_bundle(args.station_id)
            if bundle is None: raise ValueError("No downloaded offline window covers the current time")
            schedule, mappings = bundle["schedule"], bundle["availability"]
            now = lambda: datetime.now(timezone.utc)
        else:
            manifest, _ = client.request("GET", f"/stations/{args.station_id}/catalog/manifest")
            if args.roots:
                records = scan_roots(args.roots, args.scan_cache)
                cache.store_manifest(manifest)
                result = cache.reconcile(args.station_id, records, manifest)
                print(f"Reconciled {result.matched} catalog assets from {len(records)} local files.")
            clock = SynchronizedClock(lambda: datetime.now(timezone.utc), time.monotonic)
            clock.sample(lambda: parse_utc(client.request("GET", "/time")[0]["server_time"]))
            current = clock.now()
            schedule, _ = client.request("GET", f"/stations/{args.station_id}/schedule",
                query={"from": current.isoformat(), "to": (current + timedelta(days=1)).isoformat()})
            mappings, now = cache.asset_mappings(args.station_id), clock.now
            if not mappings:
                mappings = {
                    str(asset["asset_id"]):
                    f"{args.server.rstrip('/')}/api/v1/public/stations/{args.station_id}/assets/{asset['asset_id']}/audio"
                    for asset in manifest.get("assets", []) if asset.get("status") == "available"
                }
                if not mappings:
                    raise ValueError("The station catalog has no playable audio assets.")
                print("No reconciled local files found; streaming hosted station audio.")
        backend = create_audio_backend(args.backend)
        timeline = Timeline(schedule)
        initial_target = timeline.target(now())
        if initial_target.mode != "play":
            raise ValueError(
                f"Schedule revision {timeline.revision} does not contain a playable item "
                "at the current station time.")
        if args.display == "visualizer":
            display = TerminalVisualizer(band_count=args.visualizer_bands,
                                         fps=args.visualizer_fps,
                                         style=args.visualizer_style)
        elif args.display == "compact":
            print(f"Playing station {args.station_id}, revision {timeline.revision}. Press Ctrl+C to stop.")
        adapter = LocalAudioAdapter(backend, mappings, lambda error: output(error))
        if not args.offline:
            telemetry_session, _ = client.request("POST", f"/stations/{args.station_id}/playback-sessions",
                                                  {"app_version": "0.1.0", "client_type": "cli"})
        while True:
            current_time = now()
            target = timeline.target(current_time)
            if telemetry_session is not None:
                current_asset = str(target.item["asset_id"]) if target.item else None
                event_type = "item_started" if current_asset != telemetry_asset and current_asset else "heartbeat"
                due = event_type == "item_started" or time.monotonic() - telemetry_last_sent >= 30
                if due:
                    payload = {"events": [{"id": str(uuid.uuid4()), "event_type": event_type,
                        "sequence": telemetry_sequence, "client_time": current_time.isoformat(),
                        "position_ms": target.position_ms if target.item else None,
                        "details": {"client": "cli"}}]}
                    try:
                        client.request("POST", f"/playback-sessions/{telemetry_session['id']}/events:batch", payload)
                        telemetry_sequence += 1; telemetry_last_sent = time.monotonic(); telemetry_asset = current_asset
                    except ClientError:
                        pass
            if display is not None:
                path = mappings.get(str(target.item["asset_id"])) if target.item else None
                display.apply(target, path, timeline.next_item(current_time))
            adapter.apply(target)
            if target.until is None: time.sleep(5)
            else:
                while now() < target.until: time.sleep(min(.25, max(.01, (target.until - now()).total_seconds())))
            if not args.offline:
                current = now()
                try:
                    candidate, _ = client.request("GET", f"/stations/{args.station_id}/schedule",
                        query={"from": current.isoformat(), "to": (current + timedelta(days=1)).isoformat()})
                    if display is not None:
                        display.set_connected(True)
                    if candidate["revision"] > timeline.revision: timeline = Timeline(candidate)
                except ClientError:
                    if display is not None:
                        display.set_connected(False)
    except KeyboardInterrupt:
        pass
    finally:
        if telemetry_session is not None:
            try: client.request("PATCH", f"/playback-sessions/{telemetry_session['id']}", {})
            except ClientError: pass
        if backend is not None:
            backend.silence()
        if display is not None:
            display.close()
        cache.close()


def play_directory(args) -> None:
    files = directory_audio_files(args.directory)
    selector = ShuffleCycle(files)
    backend = create_audio_backend(args.backend)
    played = 0
    try:
        print(f"Playing {len(files)} files in non-repeating random order. Press Ctrl+C to stop.")
        while not args.once or played < len(files):
            path = selector.next()
            print(f"Now playing: {path}")
            backend.play(str(path), 0)
            backend.wait()
            played += 1
    except KeyboardInterrupt:
        pass
    finally:
        backend.silence()


if __name__ == "__main__": main()
