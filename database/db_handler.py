"""Database PostgreSQL (Supabase) dengan fallback SQLite + retry."""

import json
import logging
import os
import sqlite3
from contextlib import contextmanager

import psycopg2

from config.settings import DB_RETRIES, DATABASE_URL
from services.retry import retry_call
from services.url_utils import normalize_url

logger = logging.getLogger("bot.db")

_postgres_ok = bool(DATABASE_URL)
_warned_fallback = False


def _using_postgres() -> bool:
    return bool(DATABASE_URL and _postgres_ok)


def get_connection():
    """Pakai PostgreSQL bila bisa; kalau gagal, fallback permanen ke SQLite."""
    global _postgres_ok, _warned_fallback
    if _using_postgres():
        try:
            return psycopg2.connect(DATABASE_URL, connect_timeout=3)
        except Exception as exc:
            _postgres_ok = False
            if not _warned_fallback:
                logger.error(
                    "PostgreSQL tidak tersedia (%s). Fallback ke SQLite data/data_bot.db",
                    str(exc).splitlines()[0],
                )
                _warned_fallback = True
    os.makedirs("data", exist_ok=True)
    return sqlite3.connect("data/data_bot.db", timeout=10)


def _placeholder() -> str:
    return "%s" if _using_postgres() else "?"


@contextmanager
def _cursor(commit: bool = False):
    """Buka koneksi + cursor, commit bila diminta, selalu tutup koneksi."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        yield cursor
        if commit:
            conn.commit()
    finally:
        conn.close()


def _run_db(operation, *, error_label: str, default=None, default_factory=None, on_retry=None):
    """Jalankan operasi DB dengan retry; saat gagal log dan pakai nilai default."""
    try:
        return retry_call(operation, retries=DB_RETRIES, delay=0.5, on_retry=on_retry)
    except Exception as exc:
        logger.error("%s: %s", error_label, exc)
        if default_factory is not None:
            return default_factory(exc)
        return default


def init_db() -> None:
    def _create():
        pk = "SERIAL PRIMARY KEY" if _using_postgres() else "INTEGER PRIMARY KEY AUTOINCREMENT"
        with _cursor(commit=True) as cursor:
            cursor.execute(f"""
                CREATE TABLE IF NOT EXISTS visited_news (
                    id {pk},
                    article_url TEXT UNIQUE NOT NULL,
                    title TEXT NOT NULL,
                    source TEXT NOT NULL,
                    sentiment TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            cursor.execute(f"""
                CREATE TABLE IF NOT EXISTS notification_log (
                    id {pk},
                    chat_id TEXT NOT NULL,
                    article_url TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS analysis_cache (
                    cache_key TEXT PRIMARY KEY,
                    analysis TEXT NOT NULL,
                    has_error INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)

    retry_call(
        _create,
        retries=DB_RETRIES,
        delay=1.0,
        on_retry=lambda attempt, exc: logger.warning("init_db retry %s: %s", attempt, exc),
    )


def health_check() -> bool:
    """Cepat: satu percobaan (tanpa backoff) agar endpoint /health tidak gantung."""
    try:
        with _cursor() as cursor:
            cursor.execute("SELECT 1")
            return cursor.fetchone() is not None
    except Exception as exc:
        logger.warning("DB health check gagal: %s", exc)
        return False


def is_seen(url: str, title: str = "") -> bool:
    """Dedup URL ternormalisasi ATAU judul persis (AMP/redirect Google News)."""
    ph = _placeholder()

    def _check():
        with _cursor() as cursor:
            cursor.execute(
                f"SELECT 1 FROM visited_news "
                f"WHERE article_url = {ph} OR title = {ph} LIMIT 1",
                (normalize_url(url), title or ""),
            )
            return cursor.fetchone() is not None

    # Fail-closed: kalau DB mati, anggap sudah pernah dilihat agar bot
    # tidak mengirim berita yang sama berulang kali.
    return _run_db(_check, error_label="Gagal cek duplikat", default=True)


def save_news(url: str, title: str, source: str, sentiment: str) -> None:
    normalized = normalize_url(url)
    ph = _placeholder()

    def _insert():
        with _cursor(commit=True) as cursor:
            if _using_postgres():
                cursor.execute(
                    f"""INSERT INTO visited_news (article_url, title, source, sentiment)
                        VALUES ({ph}, {ph}, {ph}, {ph})
                        ON CONFLICT (article_url) DO NOTHING;""",
                    (normalized, title, source, sentiment),
                )
            else:
                cursor.execute(
                    f"""INSERT OR IGNORE INTO visited_news
                        (article_url, title, source, sentiment) VALUES ({ph}, {ph}, {ph}, {ph})""",
                    (normalized, title, source, sentiment),
                )

    _run_db(_insert, error_label="Gagal simpan berita")


def save_notification_log(chat_id, url: str, status: str) -> None:
    ph = _placeholder()

    def _insert():
        with _cursor(commit=True) as cursor:
            cursor.execute(
                f"INSERT INTO notification_log (chat_id, article_url, status) "
                f"VALUES ({ph}, {ph}, {ph})",
                (str(chat_id), normalize_url(url), status),
            )

    _run_db(_insert, error_label="Gagal simpan log notifikasi")


def _time_ago_filter(
    column: str, operator: str, amount: int, unit: str, ph: str
) -> tuple[str, tuple]:
    if _using_postgres():
        return (
            f"{column} {operator} NOW() - ({ph} || ' {unit}')::INTERVAL",
            (str(amount),),
        )
    return (
        f"{column} {operator} DATETIME('now', '-{int(amount)} {unit}')",
        (),
    )


def get_recent_titles(hours: int = 48) -> list:
    """Judul berita tersimpan dalam N jam terakhir untuk dedup near-duplicate."""
    ph = _placeholder()

    def _read():
        date_filter, params = _time_ago_filter("created_at", ">=", hours, "hours", ph)
        with _cursor() as cursor:
            cursor.execute(
                f"SELECT DISTINCT title FROM visited_news "
                f"WHERE {date_filter} AND title IS NOT NULL AND title <> ''",
                params,
            )
            return [row[0] for row in cursor.fetchall()]

    return _run_db(_read, error_label="Gagal baca judul terbaru", default=[])


def get_cached_analysis(url: str, error_ttl_minutes: int = 60) -> dict | None:
    """Ambil hasil analisis AI tersimpan; error hanya valid selama TTL."""
    key = normalize_url(url)

    def _read():
        if _using_postgres():
            sql = (
                "SELECT analysis FROM analysis_cache WHERE cache_key = %s "
                "AND (has_error = 0 OR created_at >= NOW() - (%s || ' minutes')::INTERVAL)"
            )
            params = (key, str(int(error_ttl_minutes)))
        else:
            sql = (
                "SELECT analysis FROM analysis_cache WHERE cache_key = ? "
                "AND (has_error = 0 OR created_at >= DATETIME('now', ?))"
            )
            params = (key, f"-{int(error_ttl_minutes)} minutes")
        with _cursor() as cursor:
            cursor.execute(sql, params)
            row = cursor.fetchone()
        if not row:
            return None
        try:
            data = json.loads(row[0])
        except (TypeError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    return _run_db(_read, error_label="Gagal baca cache analisis", default=None)


def save_cached_analysis(url: str, analysis: dict, has_error: bool) -> None:
    key = normalize_url(url)
    payload = json.dumps(analysis, ensure_ascii=False)
    error_flag = 1 if has_error else 0

    def _save():
        with _cursor(commit=True) as cursor:
            if _using_postgres():
                cursor.execute(
                    """INSERT INTO analysis_cache (cache_key, analysis, has_error)
                       VALUES (%s, %s, %s)
                       ON CONFLICT (cache_key) DO UPDATE SET
                           analysis = EXCLUDED.analysis,
                           has_error = EXCLUDED.has_error,
                           created_at = CURRENT_TIMESTAMP""",
                    (key, payload, error_flag),
                )
            else:
                cursor.execute(
                    """INSERT OR REPLACE INTO analysis_cache
                       (cache_key, analysis, has_error) VALUES (?, ?, ?)""",
                    (key, payload, error_flag),
                )

    _run_db(_save, error_label="Gagal simpan cache analisis")


def get_stats(days: int = 7) -> dict:
    ph = _placeholder()

    def _read():
        date_filter, params = _time_ago_filter("created_at", ">=", days, "days", ph)
        with _cursor() as cursor:
            cursor.execute(
                f"SELECT sentiment, COUNT(*) FROM visited_news "
                f"WHERE {date_filter} GROUP BY sentiment",
                params,
            )
            sentiment_rows = cursor.fetchall()
            cursor.execute(
                f"SELECT status, COUNT(*) FROM notification_log "
                f"WHERE {date_filter} GROUP BY status",
                params,
            )
            notification_rows = cursor.fetchall()
        sentiments = {str(row[0]): int(row[1]) for row in sentiment_rows}
        notifications = {str(row[0]): int(row[1]) for row in notification_rows}
        return {
            "sentiments": sentiments,
            "notifications": notifications,
            "total": sum(sentiments.values()),
        }

    return _run_db(
        _read,
        error_label="Gagal baca statistik",
        default_factory=lambda exc: {"error": str(exc)},
    )


def cleanup_old_news(days: int = 7) -> None:
    ph = _placeholder()

    def _delete():
        date_filter, params = _time_ago_filter("created_at", "<", days, "days", ph)
        with _cursor(commit=True) as cursor:
            cursor.execute(f"DELETE FROM visited_news WHERE {date_filter}", params)
            cursor.execute(f"DELETE FROM notification_log WHERE {date_filter}", params)
            cursor.execute(f"DELETE FROM analysis_cache WHERE {date_filter}", params)

    _run_db(_delete, error_label="Gagal cleanup DB")
