"""Orkestrator bot berita saham: fetch -> filter -> AI -> Telegram -> DB."""

import asyncio
import json
import logging
import signal
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from config.settings import (
    AI_DELIVER_NON_CATALYST,
    AI_ERROR_RETRY_MINUTES,
    AI_MIN_IMPORTANCE,
    ARTICLE_DELAY_SECONDS,
    DAILY_BRIEFING_ENABLED,
    DAILY_BRIEFING_TIME,
    DB_CLEANUP_DAYS,
    DEDUP_LOOKBACK_HOURS,
    DEDUP_SIMILARITY_THRESHOLD,
    DIGEST_INTERVAL_HOURS,
    EVENT_CLUSTER_WINDOW_MINUTES,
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
from services.analysis_schema import (
    build_event_key,
    filter_stocks_by_watchlist,
    validate_analysis,
)
from services.daily_briefing import build_briefing, is_briefing_due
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


async def _record_tracker(analysis: dict, prefs: dict, article: dict) -> None:
    for ticker in filter_stocks_by_watchlist(analysis, prefs.get("watchlist", [])):
        await asyncio.to_thread(
            tracker.record, ticker, analysis, article["url"], article.get("title", "")
        )


def _enqueue_payload(article: dict, analysis: dict) -> dict:
    return {"article": article, "analysis": analysis}


async def _enqueue(chat_id, article: dict, analysis: dict, mode: str, attempts: int = 0) -> None:
    await asyncio.to_thread(
        db.enqueue_delivery,
        chat_id,
        article["url"],
        mode,
        _enqueue_payload(article, analysis),
        attempts,
    )


async def _requeue_or_drop(row: dict, payload: dict) -> None:
    attempts = int(row.get("attempts", 0)) + 1
    await asyncio.to_thread(db.delete_delivery, row["id"])
    if attempts >= NOTIFICATION_MAX_RETRIES:
        title = str(payload.get("article", {}).get("title", ""))[:150]
        logger.warning("Notifikasi gagal %sx untuk %s", attempts, row["url"])
        await maybe_alert(f"Notifikasi gagal {attempts}x: {title}")
        return
    await asyncio.to_thread(
        db.enqueue_delivery,
        row["chat_id"],
        row["url"],
        "retry",
        payload,
        attempts,
    )


async def deliver(article: dict, analysis: dict) -> tuple[int, int, int, int]:
    """Kirim ke semua chat; return (sent, queued, failed, skipped)."""
    sent = queued = failed = skipped = 0
    for chat_id in TELEGRAM_CHAT_IDS:
        prefs = preferences.get(chat_id)
        if prefs.get("muted") or not matches_watchlist(analysis, prefs):
            skipped += 1
            continue
        if quiet_hours_active():
            await _enqueue(chat_id, article, analysis, "quiet")
            queued += 1
            continue
        if prefs.get("digest"):
            await _enqueue(chat_id, article, analysis, "digest")
            queued += 1
            continue

        ok = await _send_news_and_log(chat_id, article, analysis, prefs)
        if ok:
            sent += 1
            await _record_tracker(analysis, prefs, article)
        elif NOTIFICATION_MAX_RETRIES <= 1:
            failed += 1
        else:
            await _enqueue(chat_id, article, analysis, "retry", attempts=1)
            queued += 1
    return sent, queued, failed, skipped


async def _flush_retries() -> None:
    rows = await asyncio.to_thread(db.get_delivery_rows, "retry")
    for row in rows:
        payload = row.get("payload") or {}
        article = payload.get("article")
        analysis = payload.get("analysis")
        if not isinstance(article, dict) or not isinstance(analysis, dict):
            await asyncio.to_thread(db.delete_delivery, row["id"])
            continue
        prefs = preferences.get(row["chat_id"])
        if prefs.get("muted") or not matches_watchlist(analysis, prefs):
            await asyncio.to_thread(db.delete_delivery, row["id"])
            continue
        ok = await _send_news_and_log(row["chat_id"], article, analysis, prefs)
        if ok:
            await _record_tracker(analysis, prefs, article)
            await asyncio.to_thread(db.delete_delivery, row["id"])
            await asyncio.to_thread(
                db.update_news_sentiment, article["url"], analysis.get("sentiment", "NEUTRAL")
            )
        else:
            await _requeue_or_drop(row, payload)


async def _flush_quiet() -> None:
    if quiet_hours_active():
        return
    rows = await asyncio.to_thread(db.get_delivery_rows, "quiet")
    for row in rows:
        payload = row.get("payload") or {}
        article = payload.get("article")
        analysis = payload.get("analysis")
        if not isinstance(article, dict) or not isinstance(analysis, dict):
            await asyncio.to_thread(db.delete_delivery, row["id"])
            continue
        prefs = preferences.get(row["chat_id"])
        if prefs.get("muted") or not matches_watchlist(analysis, prefs):
            await asyncio.to_thread(db.delete_delivery, row["id"])
            continue
        ok = await _send_news_and_log(row["chat_id"], article, analysis, prefs)
        if ok:
            await _record_tracker(analysis, prefs, article)
            await asyncio.to_thread(db.delete_delivery, row["id"])
            await asyncio.to_thread(
                db.update_news_sentiment, article["url"], analysis.get("sentiment", "NEUTRAL")
            )
        else:
            await _requeue_or_drop(row, payload)


async def _flush_digests() -> None:
    rows = await asyncio.to_thread(db.get_delivery_rows, "digest")
    if not rows:
        return
    grouped = {}
    for row in rows:
        grouped.setdefault(str(row["chat_id"]), []).append(row)

    now = now_jakarta()
    for chat_id, chat_rows in grouped.items():
        prefs = preferences.get(chat_id)
        if prefs.get("muted"):
            continue
        state_key = f"last_digest_at:{chat_id}"
        last_raw = await asyncio.to_thread(db.get_state, state_key, None)
        if last_raw:
            try:
                last = datetime.fromisoformat(str(last_raw))
            except ValueError:
                last = None
            if last is not None and (now - last) < timedelta(hours=DIGEST_INTERVAL_HOURS):
                continue

        items = []
        matching_rows = []
        for row in chat_rows:
            payload = row.get("payload") or {}
            article = payload.get("article")
            analysis = payload.get("analysis")
            if not isinstance(article, dict) or not isinstance(analysis, dict):
                await asyncio.to_thread(db.delete_delivery, row["id"])
                continue
            if not matches_watchlist(analysis, prefs):
                await asyncio.to_thread(db.delete_delivery, row["id"])
                continue
            items.append((article, analysis, prefs))
            matching_rows.append(row)
        if not items:
            continue

        caption = build_digest_caption(items)
        ok = await asyncio.to_thread(
            send_message, chat_id, caption, disable_preview=False
        )
        if ok:
            for item, row in zip(items, matching_rows):
                article, analysis, _prefs = item
                await asyncio.to_thread(db.delete_delivery, row["id"])
                await asyncio.to_thread(
                    db.save_notification_log, chat_id, article["url"], "OK"
                )
                await _record_tracker(analysis, prefs, article)
                await asyncio.to_thread(
                    db.update_news_sentiment,
                    article["url"],
                    analysis.get("sentiment", "NEUTRAL"),
                )
            metrics.increment("notifications_sent", len(matching_rows))
            await asyncio.to_thread(db.set_state, state_key, now.isoformat())
        else:
            logger.warning("Gagal kirim digest ke chat %s, dicoba lagi nanti", chat_id)


async def flush_queues() -> None:
    """Kirim ulang antrean retry, quiet-hours, dan digest yang sudah jatuh tempo."""
    await _flush_retries()
    await _flush_quiet()
    await _flush_digests()


async def _maybe_send_daily_briefing() -> None:
    if not DAILY_BRIEFING_ENABLED:
        return
    now = now_jakarta()
    for chat_id in TELEGRAM_CHAT_IDS:
        key = f"last_briefing_date:{chat_id}"
        last_date = await asyncio.to_thread(db.get_state, key, None)
        if not is_briefing_due(now, last_date, DAILY_BRIEFING_TIME):
            continue
        prefs = preferences.get(chat_id)
        if prefs.get("muted"):
            continue
        text = await asyncio.to_thread(build_briefing, chat_id, prefs)
        ok = await asyncio.to_thread(send_message, chat_id, text, disable_preview=False)
        if ok:
            await asyncio.to_thread(db.set_state, key, now.date().isoformat())
            metrics.increment("notifications_sent")
            logger.info("Ringkasan pagi terkirim ke chat %s", chat_id)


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
    cached = await asyncio.to_thread(db.get_cached_analysis, url, AI_ERROR_RETRY_MINUTES)
    if cached is not None:
        analysis = validate_analysis(cached)
    else:
        analysis = await asyncio.to_thread(analyze_news_sentiment, title, summary)
        await asyncio.to_thread(
            db.save_cached_analysis, url, analysis, bool(analysis.get("error"))
        )
    if analysis.get("error"):
        metrics.increment("ai_errors")
        logger.warning("Analisis gagal untuk '%s': %s", title[:60], analysis["error"])
        return

    importance = int(analysis.get("importance", 3))
    is_catalyst = bool(analysis.get("is_catalyst", True))
    if (
        importance < AI_MIN_IMPORTANCE
        or (not AI_DELIVER_NON_CATALYST and not is_catalyst)
    ):
        await asyncio.to_thread(
            db.save_news, url, title, article.get("source", ""), "LOW_IMPORTANCE"
        )
        metrics.increment("filtered")
        return

    event_key = build_event_key(analysis, title)
    if event_key and await asyncio.to_thread(
        db.check_event_duplicate,
        event_key,
        url,
        title,
        EVENT_CLUSTER_WINDOW_MINUTES,
    ):
        await asyncio.to_thread(
            db.save_news, url, title, article.get("source", ""), "EVENT_DUP"
        )
        metrics.increment("duplicates")
        return

    # Jaga rate limit API AI sebelum artikel berikutnya
    await asyncio.sleep(ARTICLE_DELAY_SECONDS)

    sent, queued, failed, _skipped = await deliver(article, analysis)
    if sent:
        status = analysis["sentiment"]
    elif queued:
        status = "QUEUED"
    elif failed:
        status = "FAILED"
    else:
        status = "SKIPPED"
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


def _install_signal_handlers(shutdown_event: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()

    def _handle_stop(*_args) -> None:
        if not shutdown_event.is_set():
            logger.info("Sinyal stop diterima, menghentikan bot...")
            loop.call_soon_threadsafe(shutdown_event.set)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _handle_stop)
        except (NotImplementedError, RuntimeError):
            try:
                signal.signal(sig, _handle_stop)
            except (ValueError, OSError):
                pass


async def main() -> None:
    logger.info("Bot Berita Saham Berhasil Dijalankan...")
    shutdown_event = asyncio.Event()
    _install_signal_handlers(shutdown_event)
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
        while not shutdown_event.is_set():
            try:
                if not db_ready:
                    db_ready = await _ensure_db_initialized()
                await flush_queues()
                await _maybe_send_daily_briefing()
                await process_news()
                await asyncio.to_thread(db.cleanup_old_news, DB_CLEANUP_DAYS)
                await asyncio.to_thread(tracker.evaluate_due)
                metrics.mark_success()
            except Exception as exc:
                logger.exception("Main loop error: %s", exc)
                metrics.mark_error(str(exc))
                if metrics.consecutive_failures >= 3:
                    await maybe_alert(f"Bot error beruntun: {exc}")
            if shutdown_event.is_set():
                break
            try:
                await asyncio.wait_for(
                    shutdown_event.wait(), timeout=FETCH_INTERVAL_SECONDS
                )
            except asyncio.TimeoutError:
                pass
    finally:
        if application:
            try:
                if application.updater and application.updater.running:
                    await application.updater.stop()
                await application.stop()
                await application.shutdown()
            except Exception as exc:
                logger.warning("Gagal menutup Telegram application: %s", exc)
        logger.info("Bot berhenti.")


if __name__ == "__main__":
    asyncio.run(main())
