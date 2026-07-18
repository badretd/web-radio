from datetime import datetime, timedelta, timezone

from player.core.audio import LocalAudioAdapter
from player.core.sync import RevisionSelector, SynchronizedClock, Timeline


class FakeTime:
    def __init__(self, wall, mono=0.0):
        self.wall, self.mono = wall, mono

    def wall_time(self): return self.wall
    def monotonic(self): return self.mono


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
