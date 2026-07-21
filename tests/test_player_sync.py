from datetime import datetime, timedelta, timezone

import subprocess

import pytest

from player.core.audio import (FfplayBackend, LocalAudioAdapter, ShuffleCycle,
                               create_audio_backend, directory_audio_files)
from player.core.sync import PlaybackTarget, RevisionSelector, SynchronizedClock, Timeline, parse_utc
from player.core.display import TerminalVisualizer, spectrum_bands


class FakeTime:
    def __init__(self, wall, mono=0.0):
        self.wall, self.mono = wall, mono

    def wall_time(self): return self.wall
    def monotonic(self): return self.mono


def test_api_utc_timestamp_with_z_is_supported_on_python_310():
    parsed = parse_utc("2026-07-19T03:11:06.158460Z")
    assert parsed == datetime(2026, 7, 19, 3, 11, 6, 158460, tzinfo=timezone.utc)


def test_spectrum_bands_uses_real_pcm_energy_and_timeline_exposes_next_item():
    import math
    import struct
    pcm = b"".join(struct.pack("<h", round(20_000 * math.sin(2 * math.pi * 440 * n / 8000)))
                   for n in range(800))
    bands = spectrum_bands(pcm)
    assert len(bands) == 16 and max(bands) == 1.0 and min(bands) >= 0
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    timeline = Timeline({"revision": 1, "items": [
        {"asset_id": "one", "starts_at": start.isoformat(), "duration_ms": 1000},
        {"asset_id": "two", "starts_at": (start + timedelta(seconds=1)).isoformat(), "duration_ms": 1000},
    ]})
    assert timeline.next_item(start + timedelta(milliseconds=500))["asset_id"] == "two"


def test_terminal_visualizer_erases_stale_text_between_frames(monkeypatch):
    class TerminalStream:
        def __init__(self): self.value = ""
        def isatty(self): return True
        def write(self, value): self.value += value
        def flush(self): pass

    stream = TerminalStream()
    monkeypatch.setattr("player.core.display.shutil.which", lambda name: "ffmpeg")
    monkeypatch.setattr("player.core.display.shutil.get_terminal_size", lambda fallback: (80, 24))
    visualizer = TerminalVisualizer(stream=stream, band_count=8)
    visualizer.target = PlaybackTarget(mode="silence")
    visualizer._render([0.0] * 8)
    assert "\x1b[H\x1b[J" in stream.value
    visualizer.close()


def test_two_skewed_players_align_and_wall_adjustment_does_not_move_timeline():
    server = datetime(2026, 1, 1, tzinfo=timezone.utc)
    players = []
    for skew in (-37, 52):
        fake = FakeTime(server + timedelta(seconds=skew))
        clock = SynchronizedClock(fake.wall_time, fake.monotonic)
        clock.sample(lambda: server)
        fake.mono += 5.125
        fake.wall += timedelta(hours=3)  # operating-system clock adjustment after anchoring
        players.append(clock.now())
    assert abs((players[0] - players[1]).total_seconds()) < .001
    schedule = {"revision": 1, "items": [{"asset_id": "a", "starts_at": server.isoformat(),
                                           "duration_ms": 10_000, "cue_in_ms": 500}]}
    targets = [Timeline(schedule).target(now) for now in players]
    assert abs(targets[0].position_ms - targets[1].position_ms) < 1
    assert targets[0].position_ms == 5625


def test_miss_is_silence_and_next_boundary_is_unchanged(tmp_path):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    timeline = Timeline({"revision": 1, "items": [
        {"asset_id": "missing", "starts_at": start.isoformat(), "duration_ms": 1000},
        {"asset_id": "next", "starts_at": (start + timedelta(seconds=2)).isoformat(), "duration_ms": 1000},
    ]})
    calls = []
    backend = type("Backend", (), {"play": lambda self, path, pos: calls.append((path, pos)),
                                     "silence": lambda self: calls.append("silence")})()
    adapter = LocalAudioAdapter(backend, {})
    assert adapter.apply(timeline.target(start + timedelta(milliseconds=500))) is False
    gap = timeline.target(start + timedelta(milliseconds=1500))
    assert gap.mode == "silence" and gap.until == start + timedelta(seconds=2)
    assert timeline.target(start + timedelta(milliseconds=2250)).position_ms == 250


def test_reconnect_revision_waits_for_boundary_unless_emergency():
    base = {"revision": 1, "items": []}
    selector = RevisionSelector(Timeline(base))
    assert selector.invalidate({"revision": 2, "items": []}) is False
    assert selector.current.revision == 1
    assert selector.boundary() is True and selector.current.revision == 2
    assert selector.invalidate({"revision": 3, "emergency": True, "items": []}) is True
    assert selector.current.revision == 3


def test_ffplay_backend_starts_at_position_and_stops_previous_process(monkeypatch):
    commands = []

    class Process:
        def poll(self): return None
        def terminate(self): commands.append("terminate")

    monkeypatch.setattr("player.core.audio.shutil.which", lambda name: "ffplay.exe")
    monkeypatch.setattr("player.core.audio.subprocess.Popen",
                        lambda command, **kwargs: commands.append((command, kwargs)) or Process())
    backend = FfplayBackend()
    backend.play("track.mp3", 12_345)
    backend.silence()
    assert commands[0][0] == ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet",
                              "-ss", "12.345", "track.mp3"]
    assert commands[0][1]["stdin"] is subprocess.DEVNULL
    assert commands[1] == "terminate"


def test_audio_backend_auto_falls_back_to_ffplay(monkeypatch):
    monkeypatch.setattr("player.core.audio.shutil.which",
                        lambda name: "ffplay.exe" if name == "ffplay" else None)
    assert isinstance(create_audio_backend(), FfplayBackend)


def test_audio_backend_auto_reports_missing_players(monkeypatch):
    monkeypatch.setattr("player.core.audio.shutil.which", lambda name: None)
    with pytest.raises(RuntimeError, match="mpv or ffplay"):
        create_audio_backend()


def test_local_audio_adapter_allows_hosted_http_audio():
    class Backend:
        def __init__(self): self.played = None
        def play(self, path, position_ms): self.played = (path, position_ms)
        def silence(self): pass
        def wait(self): pass

    backend = Backend()
    adapter = LocalAudioAdapter(backend, {"asset": "http://radio.test/audio/asset"})
    target = PlaybackTarget(mode="play", item={"asset_id": "asset"}, position_ms=1250)
    assert adapter.apply(target) is True
    assert backend.played == ("http://radio.test/audio/asset", 1250)


def test_shuffle_cycle_plays_every_file_before_repeating_and_avoids_boundary_repeat(tmp_path):
    files = [tmp_path / f"{name}.mp3" for name in "abcd"]
    selector = ShuffleCycle(files, __import__("random").Random(7))
    first = [selector.next() for _ in files]
    second = [selector.next() for _ in files]
    assert set(first) == set(files) and len(set(first)) == len(files)
    assert set(second) == set(files) and len(set(second)) == len(files)
    assert first[-1] != second[0]


def test_directory_audio_files_is_recursive_filtered_and_stable(tmp_path):
    nested = tmp_path / "Album"
    nested.mkdir()
    (nested / "B.MP3").write_bytes(b"audio")
    (tmp_path / "a.flac").write_bytes(b"audio")
    (tmp_path / "cover.jpg").write_bytes(b"image")
    assert directory_audio_files(tmp_path) == [
        (tmp_path / "a.flac").resolve(), (nested / "B.MP3").resolve()
    ]
    with pytest.raises(ValueError, match="No audio files"):
        ShuffleCycle([])
