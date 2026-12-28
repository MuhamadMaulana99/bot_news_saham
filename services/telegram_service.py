"""Format & pengiriman pesan Telegram (HTML aman + retry)."""

import html
import logging

import requests

from config.settings import (
    ALERT_CHAT_ID,
    HTTP_RETRIES,
    HTTP_TIMEOUT_SECONDS,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_IDS,
)
from services.analysis_schema import filter_stocks_by_watchlist
from services.date_utils import format_waktu_indo
from services.retry import retry_call

logger = logging.getLogger("bot.telegram")


def escape(value) -> str:
    """Wajib sebelum menyisipkan data berita/AI ke parse_mode HTML."""
    return html.escape(str(value if value is not None else ""), quote=True)


def _icon(sentiment: str) -> str:
    return {"BULLISH": "🟢", "BEARISH": "🔴"}.get(sentiment, "⚪")


def send_message(chat_id, text: str, *, disable_preview: bool = True) -> bool:
    if not TELEGRAM_BOT_TOKEN or not chat_id:
        logger.warning("Telegram credential belum disetting")
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": str(chat_id),
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": disable_preview,
    }

    def _post() -> bool:
        response = requests.post(url, json=payload, timeout=HTTP_TIMEOUT_SECONDS)
        if response.status_code != 200:
            raise RuntimeError(f"HTTP {response.status_code}: {response.text[:200]}")
        return True

    try:
        return retry_call(_post, retries=HTTP_RETRIES, delay=1.0)
    except Exception as exc:
        logger.error("Gagal kirim ke Telegram (chat %s): %s", chat_id, exc)
        return False


def build_caption(article: dict, analysis: dict, prefs: dict | None = None) -> str:
    sentiment = analysis.get("sentiment", "NEUTRAL")
    stocks = filter_stocks_by_watchlist(
        analysis, (prefs or {}).get("watchlist", [])
    )
    impact = str(analysis.get("impact_type", "NETRAL")).replace("_", " ")
    sector = analysis.get("impacted_sector") or "Umum / Makro"

    if stocks:
        impact_icon = {
            "POTENSI_NAIK": "📈", "POTENSI_TURUN": "📉"
        }.get(analysis.get("impact_type"), "➖")
        stock_list = ", ".join(f"<b>${escape(s)}</b>" for s in stocks)
        stocks_info = (
            f"🎯 <b>Sektor:</b> {escape(sector)}\n"
            f"{impact_icon} <b>Emiten ({escape(impact)}):</b> {stock_list}"
        )
    else:
        stocks_info = (
            f"🎯 <b>Sektor:</b> {escape(sector)}\n"
            "🌐 <b>Dampak:</b> Terasa ke sentimen indeks (IHSG)"
        )

    points = "\n".join(f"• {escape(p)}" for p in analysis.get("summary_points", []))
    return (
        f"📰 <b>[{escape(sentiment)} {_icon(sentiment)}]</b> "
        f"<a href='{escape(article.get('url', ''))}'>{escape(article.get('title', ''))}</a>\n\n"
        f"📌 <b>Sumber:</b> {escape(article.get('source', ''))}\n"
        f"🕒 <b>Waktu:</b> {escape(format_waktu_indo(article.get('published', '')))}\n\n"
        f"{stocks_info}\n\n"
        f"💡 <b>Ringkasan AI:</b>\n{points}"
    )


def send_news_notification(article: dict, analysis: dict, chat_id=None, prefs=None) -> bool:
    target = chat_id or (TELEGRAM_CHAT_IDS[0] if TELEGRAM_CHAT_IDS else None)
    caption = build_caption(article, analysis, prefs)
    return send_message(target, caption, disable_preview=False)


def build_digest_caption(items: list) -> str:
    """Ringkasan beberapa berita untuk mode digest."""
    lines = ["📊 <b>Ringkasan Berita Terkumpul</b>\n"]
    for article, analysis, _prefs in items[:10]:
        lines.append(
            f"{_icon(analysis.get('sentiment', 'NEUTRAL'))} "
            f"<a href='{escape(article.get('url', ''))}'>{escape(article.get('title', ''))}</a>"
        )
        points = analysis.get("summary_points") or []
        if points:
            lines.append(f"  • {escape(points[0])}")
    text = "\n".join(lines)
    return text[:4000]


def send_alert(text: str) -> bool:
    targets = [ALERT_CHAT_ID] if ALERT_CHAT_ID else TELEGRAM_CHAT_IDS[:1]
    for target in targets:
        if target and send_message(target, f"⚠️ <b>Bot News Alert</b>\n{escape(text)}"):
            return True
    return False
