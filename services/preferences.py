"""Preferensi tiap chat Telegram, disimpan di JSON lokal."""

import threading
from datetime import datetime, timezone

from config.settings import DEFAULT_WATCHLIST, PREFERENCES_FILE, TELEGRAM_CHAT_IDS
from services.json_store import load_json, save_json

MAX_TICKERS = 20


class PreferenceStore:
    def __init__(self, path: str = PREFERENCES_FILE):
        self.path = path
        self._lock = threading.RLock()
        self._data = self._load()
        for chat_id in TELEGRAM_CHAT_IDS:
            self.get(chat_id)

    def _default(self) -> dict:
        return {
            "watchlist": list(DEFAULT_WATCHLIST),
            "muted": False,
            "digest": False,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }

    def _load(self) -> dict:
        return load_json(self.path, {}, expected_type=dict)

    def _save(self) -> None:
        save_json(self.path, self._data, atomic=True)

    def get(self, chat_id) -> dict:
        key = str(chat_id)
        with self._lock:
            prefs = self._data.get(key)
            if not isinstance(prefs, dict):
                prefs = self._default()
                self._data[key] = prefs
                self._save()
            return dict(prefs)

    def update(self, chat_id, **changes) -> dict:
        key = str(chat_id)
        with self._lock:
            prefs = self._data.setdefault(key, self._default())
            prefs.update(changes)
            self._save()
            return dict(prefs)

    def add_tickers(self, chat_id, tickers) -> list:
        current = self.get(chat_id).get("watchlist", [])
        result = list(current)
        for ticker in tickers:
            value = str(ticker).strip().upper().lstrip("$")
            if value and value not in result and len(result) < MAX_TICKERS:
                result.append(value)
        self.update(chat_id, watchlist=result)
        return result

    def remove_tickers(self, chat_id, tickers) -> list:
        remove = {str(t).strip().upper().lstrip("$") for t in tickers}
        current = self.get(chat_id).get("watchlist", [])
        result = [t for t in current if t not in remove]
        self.update(chat_id, watchlist=result)
        return result

    def set_muted(self, chat_id, value: bool) -> dict:
        return self.update(chat_id, muted=bool(value))

    def set_digest(self, chat_id, value: bool) -> dict:
        return self.update(chat_id, digest=bool(value))

    def all(self) -> dict:
        with self._lock:
            return {key: dict(value) for key, value in self._data.items()}


store = PreferenceStore()
