from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
from typing import Protocol

from .sync import PlaybackTarget


class AudioBackend(Protocol):
    def play(self, path: str, position_ms: int) -> None: ...
    def silence(self) -> None: ...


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
            if path is None or not Path(path).is_file():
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
