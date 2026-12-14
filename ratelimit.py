"""
A small in-process rate limiter for the expensive endpoints.

Scope note: this counts per process. With one app instance (which is the
deployment shape in DEPLOYMENT.md) that is exactly right. If you ever run
more than one instance, move the counters to Postgres or Redis, otherwise
each instance allows the full limit on its own.

The point here is not abuse prevention in the abstract: every call to
/api/scribe/recognize sends an image to Gemini and costs money, so an
accidental loop in the tablet UI could run up a bill overnight.
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict

from fastapi import HTTPException

_lock = threading.Lock()
_minute: dict[str, list[float]] = defaultdict(list)
_day: dict[str, list[float]] = defaultdict(list)


def check(key: str, per_minute: int, per_day: int) -> None:
    """Raise 429 when the caller is over either limit."""
    now = time.monotonic()
    with _lock:
        recent = [t for t in _minute[key] if now - t < 60.0]
        daily = [t for t in _day[key] if now - t < 86400.0]
        if len(recent) >= per_minute:
            _minute[key] = recent
            _day[key] = daily
            raise HTTPException(
                status_code=429,
                detail="Too many handwriting reads in the last minute. Wait a moment, or type the medicine.",
            )
        if len(daily) >= per_day:
            _minute[key] = recent
            _day[key] = daily
            raise HTTPException(
                status_code=429,
                detail="Daily handwriting-read limit reached for this account.",
            )
        recent.append(now)
        daily.append(now)
        _minute[key] = recent
        _day[key] = daily


def reset() -> None:
    """Test helper."""
    with _lock:
        _minute.clear()
        _day.clear()
