"""Penghitung metrik ringan + status kesehatan bot."""

import threading
from collections import deque
from datetime import datetime, timezone

from config.settings import METRICS_FILE
from services.json_store import save_json


class Metrics:
    DEFAULT_KEYS = (
        "fetched", "duplicates", "expired", "filtered", "ai_errors",
        "processed", "notifications_sent", "notifications_failed", "fetch_errors",
    )

    def __init__(self, path: str = METRICS_FILE):
        self.path = path
        self._lock = threading.RLock()
        self.counters = {key: 0 for key in self.DEFAULT_KEYS}
        self.started_at = datetime.now(timezone.utc).isoformat()
        self.last_run = None
        self.last_error = None
        self.consecutive_failures = 0
        self.events = deque(maxlen=50)

    def increment(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self.counters[name] = self.counters.get(name, 0) + amount

    def mark_success(self) -> None:
        with self._lock:
            self.last_run = datetime.now(timezone.utc).isoformat()
            self.consecutive_failures = 0

    def mark_error(self, message: str) -> None:
        with self._lock:
            self.last_error = str(message)[:500]
            self.last_run = datetime.now(timezone.utc).isoformat()
            self.consecutive_failures += 1
            self.events.append({"time": self.last_run, "error": self.last_error})

    def snapshot(self) -> dict:
        with self._lock:
            data = {
                "started_at": self.started_at,
                "last_run": self.last_run,
                "last_error": self.last_error,
                "consecutive_failures": self.consecutive_failures,
                "counters": dict(self.counters),
                "recent_errors": list(self.events)[-10:],
            }
        self.persist(data)
        return data

    def persist(self, data: dict) -> None:
        save_json(self.path, data, swallow_errors=True)


metrics = Metrics()
