"""In-memory sliding-window rate limiter (per user) as a FastAPI dependency."""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

from fastapi import Depends, HTTPException

from backend.app.security.auth import UserContext, get_current_user


class SlidingWindowLimiter:
    def __init__(self, max_requests: int = 60, window_s: float = 60.0):
        self.max_requests, self.window_s = max_requests, window_s
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] > self.window_s:
                q.popleft()
            if len(q) >= self.max_requests:
                return False
            q.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = SlidingWindowLimiter(60, 60.0)


def rate_limited_user(user: UserContext = Depends(get_current_user)) -> UserContext:
    if not limiter.check(user.user_id):
        raise HTTPException(429, "Rate limit exceeded (60 requests/minute). Please retry shortly.",
                            headers={"Retry-After": "60"})
    return user
