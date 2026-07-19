from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable


def parse_utc(value: str) -> datetime:
    """Parse API UTC timestamps on every supported Python version."""
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


@dataclass(frozen=True)
class TimeSample:
    offset_ms: float
    round_trip_ms: float


class SynchronizedClock:
    """Server-time estimate anchored to monotonic time, immune to wall-clock jumps."""

    def __init__(self, wall_time: Callable[[], datetime], monotonic: Callable[[], float]):
        self._wall_time = wall_time
        self._monotonic = monotonic
        self._anchor_server: datetime | None = None
        self._anchor_monotonic = 0.0

    def sample(self, request_time: Callable[[], datetime], count: int = 5, keep: int = 3) -> list[TimeSample]:
        samples = []
        for _ in range(count):
            wall_before, mono_before = self._wall_time(), self._monotonic()
            server_time = request_time()
            wall_after, mono_after = self._wall_time(), self._monotonic()
            midpoint = wall_before + (wall_after - wall_before) / 2
            samples.append(TimeSample((server_time - midpoint).total_seconds() * 1000,
                                      (mono_after - mono_before) * 1000))
        selected = sorted(samples, key=lambda value: value.round_trip_ms)[:max(1, keep)]
        offset_ms = sorted(value.offset_ms for value in selected)[len(selected) // 2]
        self._anchor_server = self._wall_time() + timedelta(milliseconds=offset_ms)
        self._anchor_monotonic = self._monotonic()
        return samples

    @property
    def ready(self) -> bool:
        return self._anchor_server is not None

    def now(self) -> datetime:
        if self._anchor_server is None:
            raise RuntimeError("The synchronized clock has not been sampled")
        return self._anchor_server + timedelta(
            seconds=self._monotonic() - self._anchor_monotonic
        )


@dataclass(frozen=True)
class PlaybackTarget:
    mode: str
    item: dict | None = None
    position_ms: int = 0
    until: datetime | None = None


class Timeline:
    """Selects playback from immutable absolute boundaries; misses never cascade."""

    def __init__(self, schedule: dict):
        self.revision = schedule["revision"]
        self.emergency = bool(schedule.get("emergency", False))
        self.items = sorted(schedule["items"], key=lambda item: item["starts_at"])

    @staticmethod
    def _utc(value: str | datetime) -> datetime:
        if isinstance(value, datetime):
            return value
        return parse_utc(value)

    def target(self, now: datetime) -> PlaybackTarget:
        now = now.astimezone(timezone.utc)
        for item in self.items:
            starts = self._utc(item["starts_at"])
            end = starts + timedelta(milliseconds=int(item["duration_ms"]))
            if starts <= now < end:
                return PlaybackTarget("play", item, int(item.get("cue_in_ms", 0) + (now - starts).total_seconds() * 1000), end)
            if now < starts:
                return PlaybackTarget("silence", until=starts)
        return PlaybackTarget("silence")

    def next_item(self, now: datetime) -> dict | None:
        now = now.astimezone(timezone.utc)
        return next((item for item in self.items if self._utc(item["starts_at"]) > now), None)


class RevisionSelector:
    """Applies normal reconnect invalidations at a boundary, emergencies immediately."""

    def __init__(self, timeline: Timeline):
        self.current = timeline
        self.pending: Timeline | None = None

    def invalidate(self, schedule: dict) -> bool:
        candidate = Timeline(schedule)
        if candidate.revision <= self.current.revision:
            return False
        if candidate.emergency:
            self.current, self.pending = candidate, None
            return True
        self.pending = candidate
        return False

    def boundary(self) -> bool:
        if self.pending is None:
            return False
        self.current, self.pending = self.pending, None
        return True
