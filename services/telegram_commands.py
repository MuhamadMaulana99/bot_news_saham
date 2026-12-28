"""Perintah Telegram interaktif (opsional, aktif jika python-telegram-bot ada)."""

import logging

from config.settings import ENABLE_TELEGRAM_COMMANDS, TELEGRAM_BOT_TOKEN
from services.metrics import metrics
from services.performance_tracker import tracker
from services.preferences import store as preferences

logger = logging.getLogger("bot.commands")

try:
    from telegram import Update
    from telegram.ext import Application, CommandHandler, ContextTypes
    PTB_AVAILABLE = True
except ImportError:
    Update = object
    ContextTypes = None
    PTB_AVAILABLE = False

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
    "/status — status bot & statistik\n"
    "/feedback [TICKER] benar|salah — nilai akurasi AI\n"
    "/performance — ringkasan akurasi & perubahan harga\n\n"
    "Watchlist kosong = semua berita katalis dikirim."
)


async def _reply(update, text: str) -> None:
    await update.effective_message.reply_text(text, parse_mode="HTML")


def _chat_id(update):
    return update.effective_chat.id


async def cmd_start(update, context) -> None:
    await _reply(update, "👋 Halo! Bot siap memantau katalis saham IDX.\n\n" + HELP_TEXT)


async def cmd_help(update, context) -> None:
    await _reply(update, HELP_TEXT)


async def cmd_watch(update, context) -> None:
    if not context.args:
        await _reply(update, "Contoh: <code>/watch BBCA BBRI TLKM</code>")
        return
    tickers = preferences.add_tickers(_chat_id(update), context.args)
    await _reply(update, f"✅ Watchlist: <b>{', '.join(tickers) or '(kosong)'}</b>")


async def cmd_unwatch(update, context) -> None:
    if not context.args:
        await _reply(update, "Contoh: <code>/unwatch BBCA</code>")
        return
    tickers = preferences.remove_tickers(_chat_id(update), context.args)
    await _reply(update, f"✅ Watchlist: <b>{', '.join(tickers) or '(kosong)'}</b>")


async def cmd_watchlist(update, context) -> None:
    prefs = preferences.get(_chat_id(update))
    watchlist = ", ".join(prefs.get("watchlist", [])) or "(kosong = semua katalis)"
    status = "🔇 MUTE" if prefs.get("muted") else "🔔 Aktif"
    mode = "📊 Digest" if prefs.get("digest") else "⚡ Real-time"
    await _reply(
        update,
        f"{status} | {mode}\n🎯 Watchlist: <b>{watchlist}</b>",
    )


async def cmd_mute(update, context) -> None:
    preferences.set_muted(_chat_id(update), True)
    await _reply(update, "🔇 Notifikasi dijeda. Kirim /unmute untuk mengaktifkan.")


async def cmd_unmute(update, context) -> None:
    preferences.set_muted(_chat_id(update), False)
    await _reply(update, "🔔 Notifikasi aktif kembali.")


async def cmd_digest(update, context) -> None:
    args = [a.lower() for a in (context.args or [])]
    if not args or args[0] not in {"on", "off"}:
        await _reply(update, "Contoh: <code>/digest on</code> atau <code>/digest off</code>")
        return
    preferences.set_digest(_chat_id(update), args[0] == "on")
    await _reply(update, f"✅ Digest {'aktif' if args[0] == 'on' else 'nonaktif'}.")


async def cmd_status(update, context) -> None:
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
        f"🕒 Update terakhir: {snapshot['last_run'] or '-'}\n"
        f"✅ Diproses: {counters.get('processed', 0)} | "
        f"📨 Terkirim: {counters.get('notifications_sent', 0)}\n"
        f"⏭️ Duplikat: {counters.get('duplicates', 0)} | "
        f"🔻 Filtered: {counters.get('filtered', 0)}\n"
        f"⚠️ Gagal beruntun: {snapshot['consecutive_failures']}\n"
        f"🗄️ DB: {db_stats}"
    )
    await _reply(update, text)


_FEEDBACK_VALUES = {
    "benar": True, "betul": True, "iya": True, "true": True,
    "salah": False, "false": False, "tidak": False,
}


async def cmd_feedback(update, context) -> None:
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
    await _reply(update, tracker.add_feedback(ticker, value))


async def cmd_performance(update, context) -> None:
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
        "status": cmd_status,
        "feedback": cmd_feedback,
        "performance": cmd_performance,
    }
    for name, callback in handlers.items():
        application.add_handler(CommandHandler(name, callback))
    application.bot_data.update(bot_data or {})
    return application
