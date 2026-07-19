import hashlib
import json
import sys
import wave

import pytest

from player.cli.main import main
from player.cli.main import parser
from player.core.cache import PlayerCache
from player.core.catalog import ScanRecord, scan_roots


def test_player_help_describes_all_commands_and_global_options(capsys):
    with pytest.raises(SystemExit) as exit_info:
        parser().parse_args(["--help"])
    assert exit_info.value.code == 0
    help_text = capsys.readouterr().out
    assert "Manage and play synchronized Web Radio stations." in help_text
    assert "play" in help_text and "play a synchronized station" in help_text
    assert "play-directory" in help_text and "without repeats" in help_text
    assert "register" in help_text and "register an account" in help_text
    assert "--server SERVER" in help_text and "Web Radio server URL" in help_text


def record(path, sha256):
    return ScanRecord(str(path), sha256, 4, 1, None, "mp3", None, None, "music", {"title": path.stem})


def manifest(assets, version=1):
    return {"station_id": "station", "version": version, "generated_at": "2026-01-01T00:00:00Z", "assets": assets}


def test_scanner_incremental_hashing_full_rehash_and_filtering(tmp_path):
    root = tmp_path / "music"
    root.mkdir()
    audio = root / "track.mp3"
    audio.write_bytes(b"first")
    ignored = root / "notes.txt"
    ignored.write_text("not audio")
    cache = tmp_path / "scan.sqlite"
    first = scan_roots([root], cache)
    assert [item.path for item in first] == [str(audio.resolve())]
    assert first[0].sha256 == hashlib.sha256(b"first").hexdigest()
    assert first[0].import_item()["metadata"]["title"] == "track"
    stat = audio.stat()
    audio.write_bytes(b"other")  # same size and deliberately restored mtime
    audio.touch()
    import os
    os.utime(audio, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert scan_roots([root], cache)[0].sha256 == first[0].sha256
    assert scan_roots([root], cache, full_rehash=True)[0].sha256 == hashlib.sha256(b"other").hexdigest()
    assert len(scan_roots([root], cache, include_all=True)) == 2


def test_scanner_reads_wav_properties(tmp_path):
    path = tmp_path / "tone.wav"
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(2)
        audio.setsampwidth(2)
        audio.setframerate(8_000)
        audio.writeframes(b"\0" * 32_000)
    item = scan_roots([tmp_path], tmp_path / "scan.sqlite")[0]
    assert (item.duration_ms, item.codec, item.sample_rate, item.channels) == (1_000, "wav", 8_000, 2)


def test_scanner_reads_compressed_audio_properties_with_mutagen(tmp_path, monkeypatch):
    path = tmp_path / "track.mp3"
    path.write_bytes(b"audio")
    info = type("Info", (), {"length": 12.3456, "sample_rate": 48_000, "channels": 2})()
    monkeypatch.setattr("player.core.catalog.MutagenFile",
                        lambda candidate: type("Audio", (), {"info": info})())
    item = scan_roots([tmp_path], tmp_path / "scan.sqlite")[0]
    assert (item.duration_ms, item.codec, item.sample_rate, item.channels) == (
        12_346, "mp3", 48_000, 2)


def test_reconciliation_matches_different_roots_and_chooses_stable_duplicate(tmp_path):
    sha = "a" * 64
    first = tmp_path / "z.mp3"
    second = tmp_path / "a.mp3"
    cache = PlayerCache(tmp_path / "player.sqlite")
    data = manifest([{"asset_id": "asset", "sha256": sha, "status": "available"}])
    cache.store_manifest(data)
    result = cache.reconcile("station", [record(first, sha), record(second, sha)])
    assert result.matched == 1
    assert result.mappings == {"asset": str(second)}
    assert result.ignored == 1
    cache.close()


def test_reconciliation_reports_mismatch_missing_ignored_and_skips_unavailable(tmp_path):
    mapped = tmp_path / "mapped.mp3"
    ignored = tmp_path / "ignored.mp3"
    cache = PlayerCache(tmp_path / "player.sqlite")
    initial = manifest([
        {"asset_id": "modified", "sha256": "a" * 64, "status": "available"},
        {"asset_id": "missing", "sha256": "b" * 64, "status": "available"},
    ])
    cache.store_manifest(initial)
    cache.reconcile("station", [record(mapped, "a" * 64)], initial)
    later = manifest([
        *initial["assets"],
        {"asset_id": "retired", "sha256": "c" * 64, "status": "unavailable"},
    ], version=2)
    cache.store_manifest(later)
    result = cache.reconcile("station", [record(mapped, "d" * 64), record(ignored, "e" * 64)], later)
    assert result.matched == 0
    assert result.mismatched_asset_ids == ["modified"]
    assert result.missing_asset_ids == ["missing"]
    assert result.ignored == 2
    assert cache.latest_manifest("station")["version"] == 2
    cache.close()


def test_player_cache_requires_manifest_and_does_not_overwrite_version(tmp_path):
    cache = PlayerCache(tmp_path / "player.sqlite")
    with pytest.raises(ValueError, match="No cached manifest"):
        cache.reconcile("station", [])
    original = manifest([], version=1)
    cache.store_manifest(original)
    cache.store_manifest({**original, "generated_at": "changed"})
    assert cache.latest_manifest("station")["generated_at"] == original["generated_at"]
    cache.close()


def test_player_cli_scan_and_reconcile(tmp_path, monkeypatch, capsys):
    root = tmp_path / "root"
    root.mkdir()
    track = root / "track.mp3"
    track.write_bytes(b"audio")
    scan_cache = tmp_path / "scan.sqlite"
    monkeypatch.setattr(sys, "argv", ["web-radio-player", "scan", str(root), "--scan-cache", str(scan_cache)])
    main()
    payload = json.loads(capsys.readouterr().out)
    assert payload["assets"][0]["sha256"] == hashlib.sha256(b"audio").hexdigest()
    data = manifest([{"asset_id": "asset", "sha256": payload["assets"][0]["sha256"], "status": "available"}])
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(data))
    monkeypatch.setattr(sys, "argv", ["web-radio-player", "reconcile", str(manifest_path), str(root),
                                     "--scan-cache", str(scan_cache), "--player-cache", str(tmp_path / "player.sqlite")])
    main()
    result = json.loads(capsys.readouterr().out)
    assert result["matched"] == 1
    assert result["mappings"]["asset"] == str(track.resolve())
