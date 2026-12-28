"""Orkestrator bot berita saham: fetch -> filter -> AI -> Telegram -> DB."""

import asyncio
import json
import logging
import threading
import time
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from config.settings import (
    AI_ERROR_RETRY_MINUTES,
    ARTICLE_DELAY_SECONDS,
    DB_CLEANUP_DAYS,
    DEDUP_LOOKBACK_HOURS,
    DEDUP_SIMILARITY_THRESHOLD,
    DIGEST_INTERVAL_HOURS,
    FETCH_INTERVAL_SECONDS,
    HEALTH_PORT,
    LOG_LEVEL,
    NOTIFICATION_MAX_RETRIES,
    QUIET_HOURS_END,
    QUIET_HOURS_START,
    SKIP_WEEKENDS,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_IDS,
)
from database import db_handler as db
from fetchers.idx_fetcher import fetch_idx_announcements
from fetchers.rss_fetcher import fetch_all_rss
from fetchers.web_scraper import scrape_all_sources
from services.ai_service import analyze_news_sentiment
from services.analysis_schema import filter_stocks_by_watchlist
from services.date_utils import is_within_age, now_jakarta
from services.dedup import has_similar_title, title_fingerprint
from services.filters import is_important_news
from services.metrics import metrics
from services.performance_tracker import tracker
from services.preferences import store as preferences
from services.telegram_commands import build_application
from services.telegram_service import (
    build_digest_caption,
    send_alert,
    send_message,
    send_news_notification,
)
from services.url_utils import normalize_url, title_key

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
# Cegah httpx/httpcore mencetak URL request Telegram yang berisi bot token
for _noisy_logger in ("httpx", "httpcore"):
    logging.getLogger(_noisy_logger).setLevel(logging.WARNING)
logger = logging.getLogger("bot")

pending_delivery = []          # (chat_id, article, analysis) saat quiet hours
digest_queue = {}              # chat_id -> [(article, analysis, prefs)]
last_digest_at = {}            # chat_id -> datetime
delivery_attempts = {}         # url -> jumlah percobaan gagal
last_alert_at = 0.0


class HealthCheckHandler(BaseHTTPRequestHandler):
    def _send_body(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (ConnectionAbortedError, BrokenPipeError, OSError):
            # Client bisa memutus koneksi sebelum respons selesai (timeout probe)
            pass

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_body(status, body, "application/json; charset=utf-8")

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/health":
            db_ok = db.health_check()
            snapshot = metrics.snapshot()
            payload = {
                "status": "ok" if db_ok else "degraded",
                "database": db_ok,
                "telegram": bool(TELEGRAM_BOT_TOKEN),
                "last_run": snapshot["last_run"],
            }
            self._send_json(200 if db_ok else 503, payload)
        elif path == "/metrics":
            self._send_json(200, metrics.snapshot())
        else:
            self._send_body(200, b"Bot News Feed is Live!", "text/plain; charset=utf-8")

    def log_message(self, fmt, *args) -> None:
        logger.debug("HTTP %s", fmt % args)


def run_health_check_server() -> None:
    server = ThreadingHTTPServer(("0.0.0.0", HEALTH_PORT), HealthCheckHandler)
    server.daemon_threads = True
    server.serve_forever()


def quiet_hours_active() -> bool:
    if QUIET_HOURS_START < 0 or QUIET_HOURS_END < 0:
        return False
    hour = now_jakarta().hour
    if QUIET_HOURS_START <= QUIET_HOURS_END:
        return QUIET_HOURS_START <= hour < QUIET_HOURS_END
    return hour >= QUIET_HOURS_START or hour < QUIET_HOURS_END


def matches_watchlist(analysis: dict, prefs: dict) -> bool:
    watchlist = {str(item).strip().upper() for item in prefs.get("watchlist", [])}
    if not watchlist:
        return True
    stocks = {str(item).upper() for item in analysis.get("impacted_stocks", [])}
    return bool(watchlist & stocks)


async def maybe_alert(message: str) -> None:
    global last_alert_at
    now = time.time()
    if now - last_alert_at < 300:
        return
    last_alert_at = now
    await asyncio.to_thread(send_alert, message[:500])


async def _log_notification(chat_id, url: str, ok: bool) -> None:
    await asyncio.to_thread(db.save_notification_log, chat_id, url, "OK" if ok else "FAIL")
    if ok:
        metrics.increment("notifications_sent")
    else:
        metrics.increment("notifications_failed")


async def _send_news_and_log(chat_id, article: dict, analysis: dict, prefs: dict) -> bool:
    ok = await asyncio.to_thread(
        send_news_notification, article, analysis, chat_id, prefs
    )
    await _log_notification(chat_id, article["url"], ok)
    return ok


async def deliver(article: dict, analysis: dict) -> tuple[int, int, int, int]:
    """Kirim ke semua chat; return (sent, queued, failed, skipped)."""
    sent = queued = failed = skipped = 0
    for chat_id in TELEGRAM_CHAT_IDS:
        prefs = preferences.get(chat_id)
        if prefs.get("muted") or not matches_watchlist(analysis, prefs):
            skipped += 1
            continue
        if quiet_hours_active():
            pending_delivery.append((chat_id, article, analysis))
            queued += 1
            continue
        if prefs.get("digest"):
            digest_queue.setdefault(chat_id, []).append((article, analysis, prefs))
            queued += 1
            continue

        ok = await _send_news_and_log(chat_id, article, analysis, prefs)
        if ok:
            sent += 1
            for ticker in filter_stocks_by_watchlist(
                analysis, prefs.get("watchlist", [])
            ):
                await asyncio.to_thread(
                    tracker.record, ticker, analysis, article["url"], article.get("title", "")
                )
        else:
            failed += 1
    return sent, queued, failed, skipped


async def flush_queues() -> None:
    """Kirim ulang pesan quiet-hours dan digest yang sudah jatuh tempo."""
    if pending_delivery and not quiet_hours_active():
        batch = list(pending_delivery)
        pending_delivery.clear()
        for chat_id, article, analysis in batch:
            prefs = preferences.get(chat_id)
            await _send_news_and_log(chat_id, article, analysis, prefs)

    now = now_jakarta()
    for chat_id, items in list(digest_queue.items()):
        if not items:
            digest_queue.pop(chat_id, None)
            continue
        last = last_digest_at.get(chat_id)
        if last and (now - last) < timedelta(hours=DIGEST_INTERVAL_HOURS):
            continue
        caption = build_digest_caption(items)
        ok = await asyncio.to_thread(
            send_message, chat_id, caption, disable_preview=False
        )
        if ok:
            digest_queue.pop(chat_id, None)
            last_digest_at[chat_id] = now
            metrics.increment("notifications_sent")


async def _fetch_all_news() -> list:
    fetchers = [
        ("RSS", fetch_all_rss),
        ("Scraper", scrape_all_sources),
        ("IDX", fetch_idx_announcements),
    ]
    results = await asyncio.gather(
        *(asyncio.to_thread(fn) for _, fn in fetchers), return_exceptions=True
    )

    news_items = []
    for (name, _), result in zip(fetchers, results):
        if isinstance(result, BaseException):
            logger.error("Fetcher %s error: %s", name, result)
            metrics.increment("fetch_errors")
            continue
        news_items.extend(result)
    metrics.increment("fetched", len(news_items))
    return news_items


async def _process_article(
    article: dict,
    seen_urls: set,
    seen_title_keys: set,
    seen_fingerprints: list,
) -> None:
    title = article.get("title", "")
    url = normalize_url(article.get("url", ""))
    if not url or not title:
        return
    article["url"] = url

    title_key_value = title_key(title)
    fingerprint = title_fingerprint(title)
    if (
        url in seen_urls
        or title_key_value in seen_title_keys
        or has_similar_title(
            fingerprint, seen_fingerprints, DEDUP_SIMILARITY_THRESHOLD
        )
    ):
        metrics.increment("duplicates")
        return
    seen_urls.add(url)
    seen_title_keys.add(title_key_value)
    seen_fingerprints.append(fingerprint)

    if await asyncio.to_thread(db.is_seen, url, title):
        metrics.increment("duplicates")
        return

    if not is_within_age(article.get("published")):
        await asyncio.to_thread(
            db.save_news, url, title, article.get("source", ""), "EXPIRED"
        )
        metrics.increment("expired")
        return

    summary = article.get("summary", "")
    if not is_important_news(title, summary, url):
        await asyncio.to_thread(
            db.save_news, url, title, article.get("source", ""), "FILTERED"
        )
        metrics.increment("filtered")
        return

    logger.info("Memproses berita baru: %s", title[:120])
    analysis = await asyncio.to_thread(
        db.get_cached_analysis, url, AI_ERROR_RETRY_MINUTES
    )
    if analysis is None:
        analysis = await asyncio.to_thread(
            analyze_news_sentiment, title, summary
        )
        await asyncio.to_thread(
            db.save_cached_analysis, url, analysis, bool(analysis.get("error"))
        )
    if analysis.get("error"):
        metrics.increment("ai_errors")
        logger.warning("Analisis gagal untuk '%s': %s", title[:60], analysis["error"])
        return

    # Jaga rate limit API AI sebelum artikel berikutnya
    await asyncio.sleep(ARTICLE_DELAY_SECONDS)

    sent, queued, failed, _skipped = await deliver(article, analysis)
    if failed and sent == 0:
        attempts = delivery_attempts.get(url, 0) + 1
        delivery_attempts[url] = attempts
        if attempts >= NOTIFICATION_MAX_RETRIES:
            await asyncio.to_thread(
                db.save_news, url, title, article.get("source", ""), "FAILED"
            )
            delivery_attempts.pop(url, None)
            metrics.increment("processed")
            await maybe_alert(f"Notifikasi gagal {attempts}x: {title[:150]}")
        else:
            logger.warning("Notifikasi gagal, akan dicoba lagi: %s", title[:80])
        return

    delivery_attempts.pop(url, None)
    status = analysis["sentiment"] if sent else ("QUEUED" if queued else "SKIPPED")
    await asyncio.to_thread(db.save_news, url, title, article.get("source", ""), status)
    metrics.increment("processed")


async def process_news() -> None:
    if SKIP_WEEKENDS and now_jakarta().weekday() >= 5:
        logger.info("Akhir pekan: pemrosesan berita dilewati")
        return
    logger.info("Memeriksa berita terbaru...")
    news_items = await _fetch_all_news()
    recent_titles = await asyncio.to_thread(
        db.get_recent_titles, DEDUP_LOOKBACK_HOURS
    )

    seen_urls = set()
    seen_title_keys = set()
    seen_fingerprints = [title_fingerprint(t) for t in recent_titles]
    for article in news_items:
        try:
            await _process_article(
                article, seen_urls, seen_title_keys, seen_fingerprints
            )
        except Exception as exc:
            logger.exception("Gagal memproses artikel: %s", exc)
            metrics.increment("fetch_errors")


async def _ensure_db_initialized() -> bool:
    try:
        await asyncio.to_thread(db.init_db)
        return True
    except Exception as exc:
        logger.error("init_db gagal, mencoba lagi di siklus berikutnya: %s", exc)
        return False


async def main() -> None:
    logger.info("Bot Berita Saham Berhasil Dijalankan...")
    threading.Thread(target=run_health_check_server, daemon=True).start()

    db_ready = await _ensure_db_initialized()

    application = build_application({"db_stats": db.get_stats})
    if application:
        try:
            await application.initialize()
            await application.start()
            if application.updater:
                await application.updater.start_polling(drop_pending_updates=True)
            logger.info("Perintah Telegram aktif")
        except Exception as exc:
            logger.error("Gagal memulai perintah Telegram: %s", exc)
            application = None

    try:
        while True:
            try:
                if not db_ready:
                    db_ready = await _ensure_db_initialized()
                await flush_queues()
                await process_news()
                await asyncio.to_thread(db.cleanup_old_news, DB_CLEANUP_DAYS)
                await asyncio.to_thread(tracker.evaluate_due)
                metrics.mark_success()
            except Exception as exc:
                logger.exception("Main loop error: %s", exc)
                metrics.mark_error(str(exc))
                if metrics.consecutive_failures >= 3:
                    await maybe_alert(f"Bot error beruntun: {exc}")
            await asyncio.sleep(FETCH_INTERVAL_SECONDS)
    finally:
        if application:
            try:
                if application.updater and application.updater.running:
                    await application.updater.stop()
                await application.stop()
                await application.shutdown()
            except Exception as exc:
                logger.warning("Gagal menutup Telegram application: %s", exc)


if __name__ == "__main__":
    asyncio.run(main())
