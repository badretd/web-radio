from __future__ import annotations

from pathlib import Path
import random
import shutil
import subprocess
from typing import Protocol, Sequence
from urllib.parse import urlparse

from .catalog import AUDIO_EXTENSIONS
from .sync import PlaybackTarget


class AudioBackend(Protocol):
    def play(self, path: str, position_ms: int) -> None: ...
    def wait(self) -> None: ...
    def silence(self) -> None: ...


class ShuffleCycle:
    """Draw every item once before starting a newly shuffled cycle."""

    def __init__(self, items: Sequence[Path], rng: random.Random | None = None):
        if not items:
            raise ValueError("No audio files found")
        self.items = list(items)
        self.rng = rng or random.Random()
        self.remaining: list[Path] = []
        self.last: Path | None = None

    def next(self) -> Path:
        if not self.remaining:
            self.remaining = self.items.copy()
            self.rng.shuffle(self.remaining)
            if len(self.remaining) > 1 and self.remaining[-1] == self.last:
                self.remaining[0], self.remaining[-1] = self.remaining[-1], self.remaining[0]
        selected = self.remaining.pop()
        self.last = selected
        return selected


def directory_audio_files(directory: str | Path) -> list[Path]:
    """Return supported audio files below a directory in stable scan order."""
    root = Path(directory).expanduser()
    if not root.is_dir():
        raise ValueError(f"Not a directory: {root}")
    return sorted(
        (path.resolve() for path in root.rglob("*")
         if path.is_file() and path.suffix.lower() in AUDIO_EXTENSIONS),
        key=lambda path: str(path).casefold(),
    )


class LocalAudioAdapter:
    """Turns timeline targets into local playback, falling back to fixed silence."""

    def __init__(self, backend: AudioBackend, asset_paths: dict[str, str], on_error=None):
        self.backend, self.asset_paths, self.on_error = backend, asset_paths, on_error

    def apply(self, target: PlaybackTarget) -> bool:
        if target.mode != "play" or target.item is None:
            self.backend.silence()
            return False
        asset_id = str(target.item["asset_id"])
        path = self.asset_paths.get(asset_id)
        try:
            remote = path is not None and urlparse(path).scheme in {"http", "https"}
            if path is None or (not remote and not Path(path).is_file()):
                raise FileNotFoundError(path or asset_id)
            self.backend.play(path, target.position_ms)
            return True
        except Exception as error:
            self.backend.silence()
            if self.on_error:
                self.on_error({"code": "audio_unavailable", "asset_id": asset_id, "message": str(error)})
            return False


class MpvBackend:
    """Small concrete backend for the CLI; mpv must be installed and on PATH."""

    def __init__(self):
        if shutil.which("mpv") is None:
            raise RuntimeError("mpv is required for playback and was not found on PATH")
        self.process: subprocess.Popen | None = None

    def play(self, path: str, position_ms: int) -> None:
        self.silence()
        self.process = subprocess.Popen(
            ["mpv", "--no-video", "--really-quiet", f"--start={position_ms / 1000:.3f}", path],
            stdin=subprocess.DEVNULL,
        )

    def silence(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
        self.process = None

    def wait(self) -> None:
        if self.process is not None:
            self.process.wait()
            self.process = None


class FfplayBackend:
    """Audio backend using ffplay from an FFmpeg installation on PATH."""

    def __init__(self):
        if shutil.which("ffplay") is None:
            raise RuntimeError("ffplay is required for playback and was not found on PATH")
        self.process: subprocess.Popen | None = None

    def play(self, path: str, position_ms: int) -> None:
        self.silence()
        self.process = subprocess.Popen(
            ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet",
             "-ss", f"{position_ms / 1000:.3f}", path],
            stdin=subprocess.DEVNULL,
        )

    def silence(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
        self.process = None

    def wait(self) -> None:
        if self.process is not None:
            self.process.wait()
            self.process = None


def create_audio_backend(name: str = "auto") -> AudioBackend:
    """Create the requested CLI backend, or detect an available player."""
    if name == "mpv":
        return MpvBackend()
    if name == "ffplay":
        return FfplayBackend()
    if name != "auto":
        raise ValueError(f"Unknown audio backend: {name}")
    if shutil.which("mpv") is not None:
        return MpvBackend()
    if shutil.which("ffplay") is not None:
        return FfplayBackend()
    raise RuntimeError("Playback requires mpv or ffplay, but neither was found on PATH")
