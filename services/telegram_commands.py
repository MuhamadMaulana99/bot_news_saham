"""Perintah Telegram interaktif (opsional, aktif jika python-telegram-bot ada)."""

import asyncio
import logging
import re

from config.settings import (
    AI_DAILY_BUDGET,
    AI_DAILY_TOKEN_BUDGET,
    AI_MIN_IMPORTANCE,
    DAILY_BRIEFING_ENABLED,
    DAILY_BRIEFING_TIME,
    ENABLE_TELEGRAM_COMMANDS,
    TELEGRAM_ADMIN_IDS,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_IDS,
)
from database import db_handler as db
from services.date_utils import JAKARTA_TZ, parse_published
from services.metrics import metrics
from services.performance_tracker import tracker
from services.preferences import store as preferences
from services.telegram_service import escape, send_message
from services.usage_tracker import usage

logger = logging.getLogger("bot.commands")

try:
    from telegram import Update
    from telegram.ext import Application, CommandHandler, ContextTypes
    PTB_AVAILABLE = True
except ImportError:
    Update = object
    ContextTypes = None
    PTB_AVAILABLE = False

_ALLOWED_CHAT_IDS = {str(item) for item in TELEGRAM_CHAT_IDS} | {
    str(item) for item in TELEGRAM_ADMIN_IDS
}
_ADMIN_CHAT_IDS = {str(item) for item in TELEGRAM_ADMIN_IDS}
_TICKER_INPUT_RE = re.compile(r"^[A-Z0-9]{2,6}$")

HELP_TEXT = (
    "🤖 <b>Bot News Feed — Perintah</b>\n\n"
    "/start — pesan sambutan\n"
    "/help — daftar perintah\n"
    "/watch BBCA BBRI — tambah ticker ke watchlist\n"
    "/unwatch BBCA — hapus ticker\n"
    "/watchlist — lihat watchlist & status\n"
    "/mute — jeda notifikasi\n"
    "/unmute — aktifkan kembali\n"
    "/digest on|off — kumpulkan berita jadi 1 ringkasan\n"
    "/cari BBCA [hari] — cari berita tersimpan\n"
    "/riwayat [jumlah] — riwayat notifikasi terakhir\n"
    "/top [hari] — ticker paling sering dibahas\n"
    "/quota — pemakaian panggilan & token AI hari ini\n"
    "/status — status bot & statistik\n"
    "/feedback [TICKER] benar|salah — nilai akurasi AI\n"
    "/performance — ringkasan akurasi & perubahan harga\n"
    "/admin — info operasional (khusus admin)\n"
    "/broadcast teks — kirim pengumuman ke semua chat (khusus admin)\n\n"
    "Watchlist kosong = semua berita katalis dikirim."
)


async def _reply(update, text: str) -> None:
    await update.effective_message.reply_text(text, parse_mode="HTML")


def _chat_id(update):
    return update.effective_chat.id


async def _require_allowed(update) -> bool:
    if str(_chat_id(update)) in _ALLOWED_CHAT_IDS:
        return True
    await _reply(update, "⛔ Anda tidak diizinkan memakai bot ini.")
    return False


async def _require_admin(update) -> bool:
    if str(_chat_id(update)) in _ADMIN_CHAT_IDS:
        return True
    await _reply(update, "⛔ Perintah ini khusus admin.")
    return False


def _clean_tickers(args) -> list:
    result = []
    for arg in list(args or [])[:20]:
        value = str(arg).strip().upper().lstrip("$")
        if _TICKER_INPUT_RE.match(value) and value not in result:
            result.append(value)
    return result


def _format_when(raw) -> str:
    if raw is None:
        return "-"
    dt = parse_published(str(raw))
    if dt is None:
        return str(raw)[:16]
    return dt.astimezone(JAKARTA_TZ).strftime("%d/%m/%Y %H:%M WIB")


def _icons() -> dict:
    return {"BULLISH": "🟢", "BEARISH": "🔴", "NEUTRAL": "⚪"}


async def cmd_start(update, context) -> None:
    if not await _require_allowed(update):
        return
    await _reply(update, "👋 Halo! Bot siap memantau katalis saham IDX.\n\n" + HELP_TEXT)


async def cmd_help(update, context) -> None:
    if not await _require_allowed(update):
        return
    await _reply(update, HELP_TEXT)


async def cmd_watch(update, context) -> None:
    if not await _require_allowed(update):
        return
    tickers_input = _clean_tickers(context.args)
    if not tickers_input:
        await _reply(update, "Contoh: <code>/watch BBCA BBRI TLKM</code>")
        return
    tickers = preferences.add_tickers(_chat_id(update), tickers_input)
    await _reply(
        update,
        f"✅ Watchlist: <b>{escape(', '.join(tickers) or '(kosong)')}</b>",
    )


async def cmd_unwatch(update, context) -> None:
    if not await _require_allowed(update):
        return
    tickers_input = _clean_tickers(context.args)
    if not tickers_input:
        await _reply(update, "Contoh: <code>/unwatch BBCA</code>")
        return
    tickers = preferences.remove_tickers(_chat_id(update), tickers_input)
    await _reply(
        update,
        f"✅ Watchlist: <b>{escape(', '.join(tickers) or '(kosong)')}</b>",
    )


async def cmd_watchlist(update, context) -> None:
    if not await _require_allowed(update):
        return
    prefs = preferences.get(_chat_id(update))
    watchlist = ", ".join(prefs.get("watchlist", [])) or "(kosong = semua katalis)"
    status = "🔇 MUTE" if prefs.get("muted") else "🔔 Aktif"
    mode = "📊 Digest" if prefs.get("digest") else "⚡ Real-time"
    await _reply(
        update,
        f"{status} | {mode}\n🎯 Watchlist: <b>{escape(watchlist)}</b>",
    )


async def cmd_mute(update, context) -> None:
    if not await _require_allowed(update):
        return
    preferences.set_muted(_chat_id(update), True)
    await _reply(update, "🔇 Notifikasi dijeda. Kirim /unmute untuk mengaktifkan.")


async def cmd_unmute(update, context) -> None:
    if not await _require_allowed(update):
        return
    preferences.set_muted(_chat_id(update), False)
    await _reply(update, "🔔 Notifikasi aktif kembali.")


async def cmd_digest(update, context) -> None:
    if not await _require_allowed(update):
        return
    args = [str(a).lower() for a in (context.args or [])]
    if not args or args[0] not in {"on", "off"}:
        await _reply(update, "Contoh: <code>/digest on</code> atau <code>/digest off</code>")
        return
    preferences.set_digest(_chat_id(update), args[0] == "on")
    await _reply(update, f"✅ Digest {'aktif' if args[0] == 'on' else 'nonaktif'}.")


async def cmd_cari(update, context) -> None:
    if not await _require_allowed(update):
        return
    args = list(context.args or [])
    days = 7
    if args and str(args[-1]).isdigit():
        days = max(1, min(30, int(args[-1])))
        args = args[:-1]
    keyword = " ".join(str(arg) for arg in args).strip()[:60]
    if not keyword:
        await _reply(update, "Contoh: <code>/cari BBCA</code> atau <code>/cari dividen 14</code>")
        return
    results = await asyncio.to_thread(db.search_news, keyword, days, 5)
    if not results:
        await _reply(update, f"🔍 Tidak ada berita untuk <b>{escape(keyword)}</b> ({days} hari).")
        return
    lines = [f"🔍 <b>Hasil: {escape(keyword)}</b> ({days} hari)\n"]
    icons = _icons()
    for item in results:
        lines.append(
            f"{icons.get(item.get('sentiment'), '⚪')} "
            f"<a href='{escape(item.get('url', ''))}'>"
            f"{escape(str(item.get('title') or '')[:120])}</a>\n"
            f"   <i>{_format_when(item.get('created_at'))}</i>"
        )
    await _reply(update, "\n".join(lines)[:4000])


async def cmd_riwayat(update, context) -> None:
    if not await _require_allowed(update):
        return
    limit = 5
    args = context.args or []
    if args and str(args[0]).isdigit():
        limit = max(1, min(10, int(args[0])))
    rows = await asyncio.to_thread(db.get_chat_history, _chat_id(update), limit)
    if not rows:
        await _reply(update, "📜 Belum ada riwayat notifikasi.")
        return
    lines = ["📜 <b>Riwayat Notifikasi</b>\n"]
    icons = _icons()
    for item in rows:
        status = "✅" if str(item.get("status")) == "OK" else "⚠️"
        lines.append(
            f"{status} {icons.get(item.get('sentiment'), '⚪')} "
            f"<a href='{escape(item.get('url', ''))}'>"
            f"{escape(str(item.get('title') or '')[:110])}</a>\n"
            f"   <i>{escape(str(item.get('status', '')))} • "
            f"{_format_when(item.get('created_at'))}</i>"
        )
    await _reply(update, "\n".join(lines)[:4000])


async def cmd_top(update, context) -> None:
    if not await _require_allowed(update):
        return
    days = 7
    args = context.args or []
    if args and str(args[0]).isdigit():
        days = max(1, min(30, int(args[0])))
    counts = await asyncio.to_thread(db.get_top_tickers, days, 5)
    if not counts:
        await _reply(update, f"📊 Belum ada data ticker dalam {days} hari terakhir.")
        return
    stats = tracker.ticker_stats()
    medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"]
    lines = [f"📊 <b>Top Ticker ({days} hari)</b>\n"]
    for index, (ticker, count) in enumerate(counts):
        line = f"{medals[index] if index < len(medals) else '•'} <b>{escape(ticker)}</b>: {count}x disebut"
        info = stats.get(ticker)
        if info:
            if info.get("avg_price_change_pct") is not None:
                line += f" | avg {info['avg_price_change_pct']:+.2f}%"
            if info.get("accuracy") is not None:
                line += f" | akurasi {info['accuracy']}%"
        lines.append(line)
    await _reply(update, "\n".join(lines)[:4000])


async def cmd_quota(update, context) -> None:
    if not await _require_allowed(update):
        return
    used = usage.used_today()
    tokens = usage.tokens_today()
    token_limit = AI_DAILY_TOKEN_BUDGET
    token_text = (
        f"{tokens:,}/{token_limit:,} (sisa {max(0, token_limit - tokens):,})"
        if token_limit > 0 else f"{tokens:,} (tanpa batas)"
    )
    await _reply(
        update,
        "📊 <b>Kuota AI Hari Ini</b>\n"
        f"🔁 Panggilan: {used}/{AI_DAILY_BUDGET} "
        f"(sisa {max(0, AI_DAILY_BUDGET - used)})\n"
        f"🧮 Token: {token_text}\n"
        f"⚙️ Ambang importance: {AI_MIN_IMPORTANCE}/5\n"
        "⏰ Reset: 00:00 WIB",
    )


async def cmd_status(update, context) -> None:
    if not await _require_allowed(update):
        return
    snapshot = metrics.snapshot()
    counters = snapshot["counters"]
    db_stats = {}
    getter = context.application.bot_data.get("db_stats")
    if callable(getter):
        try:
            db_stats = getter()
        except Exception as exc:
            db_stats = {"error": str(exc)}
    text = (
        "📈 <b>Status Bot</b>\n"
        f"🕒 Update terakhir: {escape(snapshot['last_run'] or '-')}\n"
        f"✅ Diproses: {counters.get('processed', 0)} | "
        f"📨 Terkirim: {counters.get('notifications_sent', 0)}\n"
        f"⏭️ Duplikat: {counters.get('duplicates', 0)} | "
        f"🔻 Filtered: {counters.get('filtered', 0)}\n"
        f"⚠️ Gagal beruntun: {snapshot['consecutive_failures']}\n"
        f"🗄️ DB: {escape(db_stats)}"
    )
    await _reply(update, text)


async def cmd_admin(update, context) -> None:
    if not await _require_admin(update):
        return
    snapshot = metrics.snapshot()
    counters = snapshot["counters"]
    backend = db.backend_info()
    queues = db.queue_counts()
    used = usage.used_today()
    tokens = usage.tokens_today()
    queue_text = ", ".join(f"{k}: {v}" for k, v in queues.items()) or "kosong"
    text = (
        "🛠️ <b>Admin Panel</b>\n"
        f"🚀 Start: {escape(snapshot['started_at'])}\n"
        f"🕒 Last run: {escape(snapshot['last_run'] or '-')}\n"
        f"🗄️ DB: {escape(backend)}\n"
        f"📦 Antrean: {escape(queue_text)}\n"
        f"🧮 AI hari ini: {used} call, {tokens:,} token\n"
        f"🧹 Filtered: {counters.get('filtered', 0)} | "
        f"Duplikat: {counters.get('duplicates', 0)} | "
        f"Error fetch: {counters.get('fetch_errors', 0)}\n"
        f"⚠️ Gagal beruntun: {snapshot['consecutive_failures']}\n"
        f"❗ Error terakhir: {escape(snapshot['last_error'] or '-')}\n"
        f"⏰ Briefing: {'on' if DAILY_BRIEFING_ENABLED else 'off'} @ {escape(DAILY_BRIEFING_TIME)} WIB\n"
        f"📊 AI importance minimal: {AI_MIN_IMPORTANCE}/5"
    )
    await _reply(update, text[:4000])


async def cmd_broadcast(update, context) -> None:
    if not await _require_admin(update):
        return
    message = " ".join(str(arg) for arg in (context.args or [])).strip()
    if not message:
        await _reply(update, "Contoh: <code>/broadcast Info maintenance malam ini</code>")
        return
    if len(message) > 3500:
        await _reply(update, "Pesan terlalu panjang (maks 3500 karakter).")
        return
    targets = set(str(item) for item in TELEGRAM_CHAT_IDS)
    targets.update(str(key) for key in preferences.all().keys())
    if not targets:
        await _reply(update, "Tidak ada chat tujuan.")
        return
    text = "📢 <b>Pengumuman</b>\n" + escape(message)
    sent = failed = 0
    for target in sorted(targets):
        ok = await asyncio.to_thread(send_message, target, text)
        if ok:
            sent += 1
        else:
            failed += 1
    await _reply(update, f"📢 Broadcast selesai: {sent} terkirim, {failed} gagal.")


_FEEDBACK_VALUES = {
    "benar": True, "betul": True, "iya": True, "true": True,
    "salah": False, "false": False, "tidak": False,
}


async def cmd_feedback(update, context) -> None:
    if not await _require_allowed(update):
        return
    args = context.args or []
    lowered = [str(arg).lower() for arg in args]
    value = next((_FEEDBACK_VALUES[word] for word in lowered if word in _FEEDBACK_VALUES), None)
    if value is None:
        await _reply(update, "Contoh: <code>/feedback BBCA benar</code>")
        return
    ticker = next(
        (str(arg).upper() for arg, word in zip(args, lowered) if word not in _FEEDBACK_VALUES),
        None,
    )
    await _reply(update, escape(tracker.add_feedback(ticker, value)))


async def cmd_performance(update, context) -> None:
    if not await _require_allowed(update):
        return
    data = tracker.summary()
    accuracy = (
        f"{data['feedback_accuracy']}%" if data["feedback_accuracy"] is not None else "-"
    )
    price = (
        f"{data['avg_price_change_pct']}%"
        if data["avg_price_change_pct"] is not None else "-"
    )
    await _reply(
        update,
        "📊 <b>Performa Rekomendasi</b>\n"
        f"Total: {data['total']} | Feedback: {data['feedback_count']}\n"
        f"🎯 Akurasi feedback: {accuracy}\n"
        f"💹 Rata-rata perubahan harga: {price} "
        f"({data['priced_count']} emiten)",
    )


def build_application(bot_data: dict | None = None):
    """Baca perintah via polling; mengembalikan None bila tidak tersedia."""
    if not PTB_AVAILABLE:
        logger.warning("python-telegram-bot tidak terpasang; perintah Telegram nonaktif")
        return None
    if not ENABLE_TELEGRAM_COMMANDS or not TELEGRAM_BOT_TOKEN:
        logger.info("Perintah Telegram tidak diaktifkan")
        return None

    application = Application.builder().token(TELEGRAM_BOT_TOKEN).build()
    handlers = {
        "start": cmd_start,
        "help": cmd_help,
        "watch": cmd_watch,
        "unwatch": cmd_unwatch,
        "watchlist": cmd_watchlist,
        "mute": cmd_mute,
        "unmute": cmd_unmute,
        "digest": cmd_digest,
        "cari": cmd_cari,
        "riwayat": cmd_riwayat,
        "top": cmd_top,
        "quota": cmd_quota,
        "status": cmd_status,
        "admin": cmd_admin,
        "broadcast": cmd_broadcast,
        "feedback": cmd_feedback,
        "performance": cmd_performance,
    }
    for name, callback in handlers.items():
        application.add_handler(CommandHandler(name, callback))
    application.bot_data.update(bot_data or {})
    return application
