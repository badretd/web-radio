from __future__ import annotations

import math
import shutil
import struct
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from .sync import PlaybackTarget


def spectrum_bands(pcm: bytes, sample_rate: int = 8000, count: int = 16) -> list[float]:
    """Return normalized log-spaced band energy from mono signed-16 PCM."""
    usable = len(pcm) - len(pcm) % 2
    samples = struct.unpack(f"<{usable // 2}h", pcm[:usable]) if usable else ()
    if not samples:
        return [0.0] * count
    frequencies = [60 * (3600 / 60) ** (index / max(1, count - 1)) for index in range(count)]
    energies = []
    for frequency in frequencies:
        omega = 2 * math.pi * frequency / sample_rate
        cosine = 2 * math.cos(omega)
        previous = before_previous = 0.0
        for sample in samples:
            current = sample + cosine * previous - before_previous
            before_previous, previous = previous, current
        power = before_previous ** 2 + previous ** 2 - cosine * previous * before_previous
        energies.append(math.sqrt(max(0.0, power)) / (len(samples) * 32768))
    peak = max(energies) or 1.0
    return [min(1.0, math.sqrt(value / peak)) for value in energies]


class TerminalVisualizer:
    """Full-screen real spectrum and now-playing display driven by FFmpeg PCM."""

    def __init__(self, stream=None, *, band_count: int = 16, fps: int = 10,
                 style: str = "blocks"):
        if shutil.which("ffmpeg") is None:
            raise RuntimeError("--display visualizer requires ffmpeg on PATH")
        self.stream = stream or sys.stdout
        if not getattr(self.stream, "isatty", lambda: False)():
            raise RuntimeError("--display visualizer requires an interactive terminal")
        self.process: subprocess.Popen | None = None
        self.band_count = band_count
        self.chunk_bytes = max(2, (8000 // fps) * 2)
        self.bar_character = "█" if style == "blocks" else "#"
        self.connected = True
        self.thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.target: PlaybackTarget | None = None
        self.next_item: dict | None = None
        self.started = 0.0
        self.initial_position_ms = 0
        self.asset_id: str | None = None
        self.stream.write("\x1b[?1049h\x1b[?25l")
        self.stream.flush()

    @staticmethod
    def _title(item: dict | None) -> str:
        if not item:
            return "Silence"
        metadata = item.get("asset", {}).get("metadata", {})
        return metadata.get("title") or str(item.get("asset_id", "Unknown track"))

    def apply(self, target: PlaybackTarget, path: str | None, next_item: dict | None) -> None:
        asset_id = str(target.item["asset_id"]) if target.item else None
        self.next_item = next_item
        if asset_id == self.asset_id:
            return
        self._stop_analyzer()
        self.target, self.asset_id = target, asset_id
        self.started, self.initial_position_ms = time.monotonic(), target.position_ms
        if target.mode != "play" or path is None:
            self._render([0.0] * self.band_count)
            return
        self.stop_event.clear()
        self.process = subprocess.Popen(
            ["ffmpeg", "-re", "-ss", f"{target.position_ms / 1000:.3f}", "-i", path,
             "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-loglevel", "quiet", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
        )
        self.thread = threading.Thread(target=self._analyze, daemon=True)
        self.thread.start()

    def _analyze(self) -> None:
        assert self.process is not None and self.process.stdout is not None
        while not self.stop_event.is_set():
            block = self.process.stdout.read(self.chunk_bytes)
            if not block:
                break
            self._render(spectrum_bands(block, count=self.band_count))

    def _render(self, bands: list[float]) -> None:
        width, height = shutil.get_terminal_size((80, 24))
        chart_height = max(4, height - 8)
        bar_width = max(1, min(4, (width - 2) // len(bands) - 1))
        levels = [round(value * chart_height) for value in bands]
        rows = []
        for row in range(chart_height, 0, -1):
            rows.append(" ".join((self.bar_character * bar_width if level >= row else " " * bar_width)
                                 for level in levels)[:width])
        item = self.target.item if self.target else None
        position = self.initial_position_ms + int((time.monotonic() - self.started) * 1000)
        duration = int(item.get("duration_ms", 0)) if item else 0
        progress = f"{position // 60000:02d}:{position // 1000 % 60:02d} / {duration // 60000:02d}:{duration // 1000 % 60:02d}"
        footer = [f"Now:  {self._title(item)}", f"Next: {self._title(self.next_item)}",
                  f"Time: {progress}    Station: {'online' if self.connected else 'offline (cached timeline)'}"
                  f"    Local: {datetime.now().astimezone().strftime('%H:%M:%S')}",
                  "Ctrl+C to stop"]
        # Erase the remainder of the alternate screen. A shorter title or
        # status line must not leave characters from the previous frame.
        self.stream.write("\x1b[H\x1b[J" + "\n".join(rows + footer))
        self.stream.flush()

    def set_connected(self, connected: bool) -> None:
        self.connected = connected

    def _stop_analyzer(self) -> None:
        self.stop_event.set()
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
        if self.thread is not None and self.thread is not threading.current_thread():
            self.thread.join(timeout=1)
        self.process = self.thread = None

    def close(self) -> None:
        self._stop_analyzer()
        self.stream.write("\x1b[?25h\x1b[?1049l")
        self.stream.flush()
