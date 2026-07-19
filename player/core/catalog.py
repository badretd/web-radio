from __future__ import annotations

import hashlib
import sqlite3
import wave
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable

from mutagen import File as MutagenFile
from mutagen import MutagenError

AUDIO_EXTENSIONS = {".aac", ".aif", ".aiff", ".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wav", ".wma"}


@dataclass(frozen=True)
class ScanRecord:
    path: str
    sha256: str
    byte_size: int
    modified_ns: int
    duration_ms: int | None
    codec: str | None
    sample_rate: int | None
    channels: int | None
    kind: str
    metadata: dict

    def import_item(self) -> dict:
        value = asdict(self)
        value.pop("path")
        value.pop("modified_ns")
        return value


class ScanCache:
    def __init__(self, path: str | Path):
        self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS scan_cache (path TEXT PRIMARY KEY, byte_size INTEGER NOT NULL, modified_ns INTEGER NOT NULL, sha256 TEXT NOT NULL)"
        )

    def hash_file(self, path: Path, *, full_rehash: bool = False) -> str:
        stat = path.stat()
        row = self.connection.execute("SELECT * FROM scan_cache WHERE path = ?", (str(path),)).fetchone()
        if not full_rehash and row and row["byte_size"] == stat.st_size and row["modified_ns"] == stat.st_mtime_ns:
            return str(row["sha256"])
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        value = digest.hexdigest()
        self.connection.execute(
            "INSERT INTO scan_cache(path, byte_size, modified_ns, sha256) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(path) DO UPDATE SET byte_size=excluded.byte_size, modified_ns=excluded.modified_ns, sha256=excluded.sha256",
            (str(path), stat.st_size, stat.st_mtime_ns, value),
        )
        self.connection.commit()
        return value

    def close(self) -> None:
        self.connection.close()


def _audio_properties(path: Path) -> tuple[int | None, str | None, int | None, int | None]:
    codec = path.suffix.lower().lstrip(".") or None
    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as audio:
                rate = audio.getframerate()
                duration = round(audio.getnframes() * 1000 / rate) if rate else None
                return duration, "wav", rate or None, audio.getnchannels() or None
        except (wave.Error, EOFError):
            pass
    try:
        audio = MutagenFile(path)
        info = getattr(audio, "info", None)
        length = getattr(info, "length", None)
        if info is not None and length is not None and length > 0:
            sample_rate = getattr(info, "sample_rate", None)
            channels = getattr(info, "channels", None)
            return round(length * 1000), codec, sample_rate, channels
    except (MutagenError, OSError, ValueError):
        # Keep the asset discoverable; publishing a smart schedule will provide
        # a precise missing-duration error until the file can be decoded.
        pass
    return None, codec, None, None


def scan_roots(
    roots: Iterable[str | Path], cache_path: str | Path, *, full_rehash: bool = False,
    include_all: bool = False, kind: str = "music",
) -> list[ScanRecord]:
    cache = ScanCache(cache_path)
    records: list[ScanRecord] = []
    try:
        files = sorted(
            (path.resolve() for root in roots for path in Path(root).expanduser().rglob("*") if path.is_file()),
            key=lambda path: str(path).casefold(),
        )
        for path in files:
            if not include_all and path.suffix.lower() not in AUDIO_EXTENSIONS:
                continue
            stat = path.stat()
            duration, codec, sample_rate, channels = _audio_properties(path)
            records.append(ScanRecord(
                path=str(path), sha256=cache.hash_file(path, full_rehash=full_rehash),
                byte_size=stat.st_size, modified_ns=stat.st_mtime_ns, duration_ms=duration,
                codec=codec, sample_rate=sample_rate, channels=channels, kind=kind,
                metadata={"title": path.stem, "artist": None, "album": None,
                          "track_number": None, "disc_number": None, "artwork_hash": None},
            ))
    finally:
        cache.close()
    return records
