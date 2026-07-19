import threading
import time
from collections import defaultdict, deque


class FixedWindowLimiter:
    def __init__(self, attempts: int, window_seconds: int):
        self.attempts = attempts
        self.window_seconds = window_seconds
        self._attempts: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            entries = self._attempts[key]
            while entries and entries[0] <= now - self.window_seconds:
                entries.popleft()
            if len(entries) >= self.attempts:
                return False
            entries.append(now)
            if len(self._attempts) > 10_000:
                stale = [name for name, values in self._attempts.items()
                         if not values or values[-1] <= now - self.window_seconds]
                for name in stale:
                    self._attempts.pop(name, None)
            return True
