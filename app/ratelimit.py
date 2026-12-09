"""In-memory rate limit for the /r/ and /report/ routes (app spec §10), one instance each.

Counts requests per client over a sliding minute. Held in memory only and
never written anywhere, so no IP address is stored (app spec §3.4, §9). Keys
are hashed anyway, so a memory dump holds no plain addresses either.

Behind a proxy every request appears to come from the proxy; when deploying,
key on the proxy's client header instead (app spec §10, hosting).
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections import deque


class RateLimiter:
    def __init__(self, per_minute: int, window_s: float = 60.0, clock=time.monotonic):
        self.per_minute = per_minute
        self.window_s = window_s
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, client: str | None) -> bool:
        key = hashlib.sha256((client or "unknown").encode()).hexdigest()[:16]
        now = self._clock()
        with self._lock:
            if len(self._hits) > 10_000:  # bound memory: drop idle clients
                self._prune(now)
            hits = self._hits.setdefault(key, deque())
            while hits and now - hits[0] >= self.window_s:
                hits.popleft()
            if len(hits) >= self.per_minute:
                return False
            hits.append(now)
            return True

    def _prune(self, now: float) -> None:
        for key in [k for k, v in self._hits.items() if not v or now - v[-1] >= self.window_s]:
            del self._hits[key]
