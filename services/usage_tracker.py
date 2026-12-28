"""Pembatas kuota harian panggilan & token AI (persisten di JSON)."""

import threading

from config.settings import USAGE_FILE
from services.date_utils import now_jakarta
from services.json_store import load_json, save_json


class UsageTracker:
    def __init__(self, path: str = USAGE_FILE):
        self.path = path
        self._lock = threading.RLock()
        self._usage = self._load()

    def _today(self) -> str:
        """Kuota harian mengikuti tanggal WIB (reset 00:00 WIB)."""
        return now_jakarta().date().isoformat()

    def _load(self) -> dict:
        return load_json(self.path, {}, expected_type=dict)

    def _save(self) -> None:
        save_json(self.path, self._usage, ensure_ascii=True)

    @staticmethod
    def _entry(raw) -> dict:
        """Normalisasi entri lama (int) maupun format baru ({calls, tokens})."""
        if isinstance(raw, dict):
            return {
                "calls": int(raw.get("calls", 0) or 0),
                "tokens": int(raw.get("tokens", 0) or 0),
            }
        try:
            return {"calls": int(raw), "tokens": 0}
        except (TypeError, ValueError):
            return {"calls": 0, "tokens": 0}

    def used_today(self) -> int:
        with self._lock:
            return self._entry(self._usage.get(self._today()))["calls"]

    def tokens_today(self) -> int:
        with self._lock:
            return self._entry(self._usage.get(self._today()))["tokens"]

    def can_spend(self, limit: int, token_limit: int | None = None) -> bool:
        if self.used_today() >= limit:
            return False
        if token_limit is not None and self.tokens_today() >= token_limit:
            return False
        return True

    def spend(self, tokens: int = 0) -> int:
        with self._lock:
            today = self._today()
            month_start = today[:8] + "01"
            self._usage = {
                day: self._entry(value)
                for day, value in self._usage.items()
                if day >= month_start
            }
            entry = self._entry(self._usage.get(today))
            entry["calls"] += 1
            entry["tokens"] += int(tokens or 0)
            self._usage[today] = entry
            self._save()
            return entry["calls"]

    def add_tokens(self, tokens: int) -> int:
        amount = int(tokens or 0)
        if amount <= 0:
            return self.tokens_today()
        with self._lock:
            today = self._today()
            entry = self._entry(self._usage.get(today))
            entry["tokens"] += amount
            self._usage[today] = entry
            self._save()
            return entry["tokens"]


usage = UsageTracker()
