from __future__ import annotations

import threading
from contextlib import contextmanager


class PlayerLockManager:
    """Per-player mutex. Replace with a fenced Redis lease for multi-process deployments."""
    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[str, threading.RLock] = {}

    @contextmanager
    def acquire(self, player_id: str):
        with self._guard:
            lock = self._locks.setdefault(player_id, threading.RLock())
        with lock:
            yield
