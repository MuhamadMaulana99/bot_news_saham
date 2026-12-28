"""Catat rekomendasi AI, feedback user, dan (opsional) perubahan harga."""

import logging
import threading
from datetime import datetime, timedelta, timezone

from config.settings import (
    ENABLE_PRICE_CHECK,
    HTTP_TIMEOUT_SECONDS,
    PERFORMANCE_CHECK_HOURS,
    PERFORMANCE_FILE,
)
from services.http_client import http_get
from services.json_store import load_json, save_json

logger = logging.getLogger("bot.performance")

YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}.JK"


class PerformanceTracker:
    def __init__(self, path: str = PERFORMANCE_FILE):
        self.path = path
        self._lock = threading.RLock()
        self._records = self._load()

    def _load(self) -> list:
        return load_json(self.path, [], expected_type=list)

    def _save(self) -> None:
        save_json(self.path, self._records, atomic=True)

    def record(self, ticker: str, analysis: dict, url: str, title: str) -> None:
        with self._lock:
            self._records.append({
                "ticker": str(ticker).upper(),
                "sentiment": analysis.get("sentiment", "NEUTRAL"),
                "impact_type": analysis.get("impact_type", "NETRAL"),
                "url": url,
                "title": title[:160],
                "sent_at": datetime.now(timezone.utc).isoformat(),
                "feedback": None,
                "price_change_pct": None,
                "checked": False,
            })
            if len(self._records) > 1000:
                self._records = self._records[-1000:]
            self._save()

    def add_feedback(self, ticker: str | None, correct: bool) -> str:
        """Berikan feedback pada rekomendasi terakhir (opsional sesuai ticker)."""
        with self._lock:
            candidates = [
                item for item in reversed(self._records)
                if (not ticker or item["ticker"] == ticker.upper())
            ]
            if not candidates:
                return "Belum ada rekomendasi untuk ticker tersebut."
            candidates[0]["feedback"] = "BENAR" if correct else "SALAH"
            self._save()
            item = candidates[0]
            return f"Feedback {item['feedback']} untuk {item['ticker']} ({item['title'][:60]})."

    def due(self, limit: int = 20) -> list:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=PERFORMANCE_CHECK_HOURS)
        with self._lock:
            result = []
            for item in self._records:
                if item.get("checked"):
                    continue
                try:
                    if datetime.fromisoformat(item["sent_at"]) <= cutoff:
                        result.append(item)
                except (KeyError, ValueError):
                    continue
                if len(result) >= limit:
                    break
            return result

    def mark_checked(self, item: dict, price_change_pct: float | None) -> None:
        with self._lock:
            for record in self._records:
                if record is item or (
                    record["ticker"] == item["ticker"]
                    and record["sent_at"] == item["sent_at"]
                ):
                    record["price_change_pct"] = price_change_pct
                    record["checked"] = True
            self._save()

    def summary(self) -> dict:
        with self._lock:
            records = list(self._records)
        feedback = [r["feedback"] for r in records if r.get("feedback")]
        priced = [r["price_change_pct"] for r in records if r.get("price_change_pct") is not None]
        return {
            "total": len(records),
            "feedback_count": len(feedback),
            "feedback_accuracy": round(
                sum(1 for f in feedback if f == "BENAR") / len(feedback) * 100, 1
            ) if feedback else None,
            "avg_price_change_pct": round(sum(priced) / len(priced), 2) if priced else None,
            "priced_count": len(priced),
        }

    def ticker_stats(self) -> dict:
        with self._lock:
            records = list(self._records)
        stats = {}
        for item in records:
            ticker = str(item.get("ticker", "")).upper()
            if not ticker:
                continue
            entry = stats.setdefault(ticker, {
                "total": 0, "feedback_total": 0, "feedback_correct": 0, "priced": [],
            })
            entry["total"] += 1
            if item.get("feedback"):
                entry["feedback_total"] += 1
                if item["feedback"] == "BENAR":
                    entry["feedback_correct"] += 1
            if item.get("price_change_pct") is not None:
                entry["priced"].append(item["price_change_pct"])
        result = {}
        for ticker, entry in stats.items():
            priced = entry["priced"]
            result[ticker] = {
                "total": entry["total"],
                "feedback_total": entry["feedback_total"],
                "accuracy": (
                    round(entry["feedback_correct"] / entry["feedback_total"] * 100, 1)
                    if entry["feedback_total"] else None
                ),
                "avg_price_change_pct": (
                    round(sum(priced) / len(priced), 2) if priced else None
                ),
            }
        return result

    def evaluate_due(self) -> None:
        """Cek harga historis via Yahoo Finance; gagalnya ditandai null, bukan error."""
        if not ENABLE_PRICE_CHECK:
            return
        for item in self.due():
            try:
                sent_at = datetime.fromisoformat(item["sent_at"])
                response = http_get(
                    YAHOO_CHART.format(ticker=item["ticker"]),
                    params={
                        "period1": int(sent_at.timestamp()),
                        "period2": int(datetime.now(timezone.utc).timestamp()),
                        "interval": "1d",
                    },
                    headers={"User-Agent": "Mozilla/5.0 (compatible; BotNewsFeed/1.0)"},
                    timeout=HTTP_TIMEOUT_SECONDS,
                    retries=1,
                    delay=1.0,
                )
                result = response.json()["chart"]["result"][0]
                closes = result["indicators"]["quote"][0].get("close", [])
                closes = [c for c in closes if c is not None]
                change = (closes[-1] / closes[0] - 1) * 100 if len(closes) >= 2 else None
                self.mark_checked(item, round(change, 2) if change is not None else None)
            except Exception as exc:
                logger.warning("Gagal cek harga %s: %s", item["ticker"], exc)
                self.mark_checked(item, None)


tracker = PerformanceTracker()
