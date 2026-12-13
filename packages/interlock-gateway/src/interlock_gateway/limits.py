"""Per-run and per-agent rate limits.

``SlidingWindowLimiter`` counts in this process (one gateway, or dev). ``DbLimiter``
counts in Postgres, so several gateway replicas enforce one limit together
(INTERLOCK_RATE_LIMIT_BACKEND=db, ADR 0022). Both expose ``allow(key, limit)``.
"""

from __future__ import annotations

import random
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Protocol

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, sessionmaker

from interlock_core.db import session_scope
from interlock_core.models import RateLimitWindow

WINDOW_SECONDS = 60.0


class Limiter(Protocol):
    def allow(self, key: str, limit: int) -> bool: ...


class SlidingWindowLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int) -> bool:
        if limit <= 0:
            return True
        now = time.monotonic()
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and now - hits[0] > WINDOW_SECONDS:
                hits.popleft()
            if len(hits) >= limit:
                return False
            hits.append(now)
            return True


class DbLimiter:
    """Sliding-window estimate over two fixed one-minute windows, shared through the
    database: count = this minute + last minute weighted by how much of it still overlaps
    the window. One atomic upsert per call; refused calls count too (they are attempts)."""

    def __init__(
        self, sessions: sessionmaker[Session], now: Callable[[], float] = time.time
    ) -> None:
        self._sessions = sessions
        self._now = now

    def allow(self, key: str, limit: int) -> bool:
        if limit <= 0:
            return True
        now = self._now()
        window = int(now // WINDOW_SECONDS)
        with session_scope(self._sessions) as s:
            current = self._increment(s, key, window)
            previous = (
                s.execute(
                    select(RateLimitWindow.count).where(
                        RateLimitWindow.key == key, RateLimitWindow.window_start == window - 1
                    )
                ).scalar_one_or_none()
                or 0
            )
            if random.random() < 0.01:  # noqa: S311 - pruning cadence, not security
                s.execute(delete(RateLimitWindow).where(RateLimitWindow.window_start < window - 1))
        overlap = 1.0 - (now % WINDOW_SECONDS) / WINDOW_SECONDS
        return current + previous * overlap <= limit

    @staticmethod
    def _increment(s: Session, key: str, window: int) -> int:
        insert = pg_insert if s.get_bind().dialect.name == "postgresql" else sqlite_insert
        upsert = (
            insert(RateLimitWindow)
            .values(key=key, window_start=window, count=1)
            .on_conflict_do_update(
                index_elements=["key", "window_start"],
                set_={"count": RateLimitWindow.count + 1},
            )
            .returning(RateLimitWindow.count)
        )
        return int(s.execute(upsert).scalar_one())
