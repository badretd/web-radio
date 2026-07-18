from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from player.core.cache import PlayerCache
from player.core.catalog import scan_roots


def main() -> None:
    parser = argparse.ArgumentParser(prog="web-radio-player")
    subparsers = parser.add_subparsers(dest="command", required=True)
    scan = subparsers.add_parser("scan", help="scan folders and emit a server import payload")
    scan.add_argument("roots", nargs="+")
    scan.add_argument("--scan-cache", default=".web-radio-scan.sqlite3")
    scan.add_argument("--full-rehash", action="store_true")
    scan.add_argument("--include-all", action="store_true")
    reconcile = subparsers.add_parser("reconcile", help="map scanned files to a downloaded manifest")
    reconcile.add_argument("manifest")
    reconcile.add_argument("roots", nargs="+")
    reconcile.add_argument("--scan-cache", default=".web-radio-scan.sqlite3")
    reconcile.add_argument("--player-cache", default=".web-radio-player.sqlite3")
    reconcile.add_argument("--full-rehash", action="store_true")
    args = parser.parse_args()
    records = scan_roots(args.roots, args.scan_cache, full_rehash=args.full_rehash,
                         include_all=getattr(args, "include_all", False))
    if args.command == "scan":
        print(json.dumps({"assets": [record.import_item() for record in records]}, indent=2))
        return
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    cache = PlayerCache(args.player_cache)
    try:
        cache.store_manifest(manifest)
        result = cache.reconcile(str(manifest["station_id"]), records, manifest)
        print(json.dumps(asdict(result), indent=2))
    finally:
        cache.close()


if __name__ == "__main__":
    main()
