"""Ringkasan pasar pagi (08:00 WIB) di luar notifikasi berita individual."""

import logging
from concurrent.futures import ThreadPoolExecutor

from database import db_handler as db
from services.date_utils import format_waktu_indo, now_jakarta
from services.http_client import http_get
from services.telegram_service import escape

logger = logging.getLogger("bot.briefing")

YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
YAHOO_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; BotNewsFeed/1.0)"}


def parse_briefing_time(text: str) -> tuple[int, int]:
    try:
        hour_str, minute_str = str(text).strip().split(":", 1)
        hour, minute = int(hour_str), int(minute_str)
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return hour, minute
    except (AttributeError, ValueError):
        pass
    return 8, 0


def is_briefing_due(now_dt, last_date: str | None, time_text: str = "08:00") -> bool:
    hour, minute = parse_briefing_time(time_text)
    today = now_dt.date().isoformat()
    if last_date == today:
        return False
    return (now_dt.hour, now_dt.minute) >= (hour, minute)


def _price_change(symbol: str) -> float | None:
    try:
        response = http_get(
            YAHOO_CHART.format(symbol=symbol),
            params={"range": "5d", "interval": "1d"},
            headers=YAHOO_HEADERS,
            retries=1,
            delay=1.0,
        )
        result = response.json()["chart"]["result"][0]
        closes = [
            value
            for value in result["indicators"]["quote"][0].get("close", [])
            if value is not None
        ]
        if len(closes) < 2 or not closes[-2]:
            return None
        return (closes[-1] / closes[-2] - 1) * 100
    except Exception as exc:
        logger.debug("Gagal ambil harga %s: %s", symbol, exc)
        return None


def _format_change(change: float | None) -> str:
    if change is None:
        return "data tidak tersedia"
    icon = "📈" if change > 0 else ("📉" if change < 0 else "➖")
    return f"{icon} {change:+.2f}%"


def build_briefing(chat_id, prefs: dict | None = None) -> str:
    prefs = prefs or {}
    now = now_jakarta()
    watchlist = [
        str(item).strip().upper()
        for item in prefs.get("watchlist", [])
        if str(item).strip()
    ][:8]

    symbols = {"IHSG": "%5EJKSE"}
    for ticker in watchlist:
        symbols[ticker] = f"{ticker}.JK"
    with ThreadPoolExecutor(max_workers=4) as executor:
        changes = dict(zip(symbols, executor.map(_price_change, symbols.values())))

    lines = [
        "☀️ <b>Ringkasan Pasar Pagi</b>",
        f"🕒 {escape(format_waktu_indo(now.isoformat()))}",
        "",
        "<b>Indeks &amp; Watchlist</b>",
        f"• IHSG: {_format_change(changes.get('IHSG'))}",
    ]
    for ticker in watchlist:
        lines.append(f"• ${escape(ticker)}: {_format_change(changes.get(ticker))}")

    news = db.get_recent_news_since(24, limit=8)
    lines.extend(["", "<b>Katalis 24 Jam Terakhir</b>"])
    if not news:
        lines.append("Belum ada berita katalis dalam 24 jam terakhir.")
    else:
        icons = {"BULLISH": "🟢", "BEARISH": "🔴", "NEUTRAL": "⚪"}
        for item in news:
            title = str(item.get("title") or "").strip()
            url = str(item.get("url") or "")
            sentiment = item.get("sentiment") or "NEUTRAL"
            line = (
                f"{icons.get(sentiment, '⚪')} "
                f"<a href='{escape(url)}'>{escape(title[:140])}</a>"
            )
            if sum(len(entry) + 1 for entry in lines) + len(line) > 3800:
                break
            lines.append(line)

    lines.extend(["", "<i>Ringkasan otomatis, bukan rekomendasi investasi.</i>"])
    return "\n".join(lines)[:4000]
