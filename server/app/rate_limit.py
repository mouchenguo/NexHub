"""Small in-process rate limiter for authentication and upload abuse controls."""
from __future__ import annotations

import threading
import time
from collections import deque

from fastapi import HTTPException

_LOCK = threading.Lock()
_EVENTS: dict[str, deque[float]] = {}


def enforce_rate_limit(
    key: str,
    *,
    limit: int,
    window_seconds: int,
    message: str = "请求过于频繁，请稍后再试",
) -> None:
    """Reject when more than ``limit`` events occur during the sliding window."""
    now = time.monotonic()
    cutoff = now - max(1, int(window_seconds))
    with _LOCK:
        if len(_EVENTS) > 10_000:
            expired = [
                key for key, values in _EVENTS.items() if not values or values[-1] < cutoff
            ]
            for key in expired:
                _EVENTS.pop(key, None)
        events = _EVENTS.setdefault(key, deque())
        while events and events[0] < cutoff:
            events.popleft()
        if len(events) >= max(1, int(limit)):
            retry_after = max(1, int(window_seconds - (now - events[0])))
            raise HTTPException(
                status_code=429,
                detail=message,
                headers={"Retry-After": str(retry_after)},
            )
        events.append(now)


def reset_rate_limits() -> None:
    """Clear counters; used by tests and administrative maintenance."""
    with _LOCK:
        _EVENTS.clear()
