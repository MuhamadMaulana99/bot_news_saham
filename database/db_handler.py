"""Database PostgreSQL (Supabase) dengan fallback SQLite + retry + auto-recover."""

import json
import logging
import os
import sqlite3
import time
from collections import Counter
from contextlib import contextmanager

import psycopg2

from config.settings import DB_RECONNECT_INTERVAL_SECONDS, DB_RETRIES, DATABASE_URL
from services.retry import retry_call
from services.url_utils import normalize_url

logger = logging.getLogger("bot.db")

_postgres_ok = bool(DATABASE_URL)
_warned_fallback = False
_postgres_retry_at = 0.0


def _using_postgres() -> bool:
    return bool(DATABASE_URL and _postgres_ok)


def _create_schema(cursor) -> None:
    pk = "SERIAL PRIMARY KEY" if _using_postgres() else "INTEGER PRIMARY KEY AUTOINCREMENT"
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
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS delivery_queue (
            id {pk},
            chat_id TEXT NOT NULL,
            article_url TEXT NOT NULL,
            mode TEXT NOT NULL,
            payload TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS bot_state (
            state_key TEXT PRIMARY KEY,
            state_value TEXT,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS news_events (
            event_key TEXT PRIMARY KEY,
            first_url TEXT,
            title TEXT,
            updates INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)


def _connect_postgres():
    return psycopg2.connect(DATABASE_URL, connect_timeout=3)


def _recover_postgres():
    """Coba balik ke PostgreSQL; bila berhasil siapkan skema dan pakai lagi."""
    global _postgres_ok, _warned_fallback, _postgres_retry_at
    try:
        conn = _connect_postgres()
        _postgres_ok = True
        try:
            cursor = conn.cursor()
            _create_schema(cursor)
            conn.commit()
            cursor.close()
        except Exception:
            _postgres_ok = False
            conn.close()
            raise
        _postgres_retry_at = 0.0
        _warned_fallback = False
        logger.info("PostgreSQL tersambung kembali; fallback SQLite dihentikan")
        return conn
    except Exception as exc:
        _postgres_ok = False
        _postgres_retry_at = time.monotonic() + DB_RECONNECT_INTERVAL_SECONDS
        logger.debug("PostgreSQL belum bisa dihubungi: %s", exc)
        return None


def get_connection():
    """Pakai PostgreSQL bila bisa; fallback SQLite sementara + coba ulang berkala."""
    global _postgres_ok, _warned_fallback, _postgres_retry_at
    if DATABASE_URL and not _postgres_ok:
        now = time.monotonic()
        if now >= _postgres_retry_at:
            conn = _recover_postgres()
            if conn is not None:
                return conn
    if _using_postgres():
        try:
            return _connect_postgres()
        except Exception as exc:
            _postgres_ok = False
            _postgres_retry_at = time.monotonic() + DB_RECONNECT_INTERVAL_SECONDS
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


def backend_info() -> dict:
    return {
        "backend": "PostgreSQL" if _using_postgres() else "SQLite",
        "configured_postgres": bool(DATABASE_URL),
        "fallback": bool(DATABASE_URL and not _postgres_ok),
    }


def init_db() -> None:
    def _create():
        with _cursor(commit=True) as cursor:
            _create_schema(cursor)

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


def update_news_sentiment(url: str, sentiment: str) -> None:
    ph = _placeholder()
    normalized = normalize_url(url)

    def _update():
        with _cursor(commit=True) as cursor:
            cursor.execute(
                f"UPDATE visited_news SET sentiment = {ph} WHERE article_url = {ph}",
                (sentiment, normalized),
            )

    _run_db(_update, error_label="Gagal update status berita")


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


# --- Antrean pengiriman persisten & state ---

def enqueue_delivery(chat_id, url: str, mode: str, payload: dict, attempts: int = 0) -> None:
    ph = _placeholder()
    raw = json.dumps(payload, ensure_ascii=False)

    def _insert():
        with _cursor(commit=True) as cursor:
            cursor.execute(
                f"INSERT INTO delivery_queue "
                f"(chat_id, article_url, mode, payload, attempts) "
                f"VALUES ({ph}, {ph}, {ph}, {ph}, {ph})",
                (str(chat_id), normalize_url(url), mode, raw, int(attempts)),
            )

    _run_db(_insert, error_label="Gagal enqueue pengiriman")


def get_delivery_rows(mode: str | None = None) -> list:
    ph = _placeholder()

    def _read():
        sql = (
            "SELECT id, chat_id, article_url, mode, payload, attempts "
            "FROM delivery_queue WHERE next_attempt_at <= CURRENT_TIMESTAMP"
        )
        params = ()
        if mode is not None:
            sql += f" AND mode = {ph}"
            params = (mode,)
        sql += " ORDER BY id"
        with _cursor() as cursor:
            cursor.execute(sql, params)
            rows = cursor.fetchall()
        result = []
        for row in rows:
            try:
                payload = json.loads(row[4])
            except (TypeError, ValueError):
                payload = None
            result.append({
                "id": row[0],
                "chat_id": row[1],
                "url": row[2],
                "mode": row[3],
                "payload": payload if isinstance(payload, dict) else {},
                "attempts": int(row[5] or 0),
            })
        return result

    return _run_db(_read, error_label="Gagal baca antrean pengiriman", default=[])


def update_delivery_attempt(row_id: int, attempts: int) -> None:
    ph = _placeholder()

    def _update():
        with _cursor(commit=True) as cursor:
            cursor.execute(
                f"UPDATE delivery_queue SET attempts = {ph}, "
                f"next_attempt_at = CURRENT_TIMESTAMP WHERE id = {ph}",
                (int(attempts), int(row_id)),
            )

    _run_db(_update, error_label="Gagal update antrean pengiriman")


def delete_delivery(row_id: int) -> None:
    ph = _placeholder()

    def _delete():
        with _cursor(commit=True) as cursor:
            cursor.execute(
                f"DELETE FROM delivery_queue WHERE id = {ph}", (int(row_id),)
            )

    _run_db(_delete, error_label="Gagal hapus antrean pengiriman")


def queue_counts() -> dict:
    def _read():
        with _cursor() as cursor:
            cursor.execute("SELECT mode, COUNT(*) FROM delivery_queue GROUP BY mode")
            return {str(row[0]): int(row[1]) for row in cursor.fetchall()}

    return _run_db(_read, error_label="Gagal hitung antrean", default={})


def get_state(key: str, default=None):
    ph = _placeholder()

    def _read():
        with _cursor() as cursor:
            cursor.execute(
                f"SELECT state_value FROM bot_state WHERE state_key = {ph}", (key,)
            )
            row = cursor.fetchone()
        return row[0] if row else default

    return _run_db(_read, error_label="Gagal baca state", default=default)


def set_state(key: str, value) -> None:
    ph = _placeholder()

    def _save():
        with _cursor(commit=True) as cursor:
            if _using_postgres():
                cursor.execute(
                    """INSERT INTO bot_state (state_key, state_value, updated_at)
                       VALUES (%s, %s, CURRENT_TIMESTAMP)
                       ON CONFLICT (state_key) DO UPDATE SET
                           state_value = EXCLUDED.state_value,
                           updated_at = CURRENT_TIMESTAMP""",
                    (key, str(value)),
                )
            else:
                cursor.execute(
                    """INSERT INTO bot_state (state_key, state_value, updated_at)
                       VALUES (?, ?, CURRENT_TIMESTAMP)
                       ON CONFLICT(state_key) DO UPDATE SET
                           state_value = excluded.state_value,
                           updated_at = CURRENT_TIMESTAMP""",
                    (key, str(value)),
                )

    _run_db(_save, error_label="Gagal simpan state")


# --- Clustering event ---

def check_event_duplicate(
    event_key: str, url: str, title: str, window_minutes: int
) -> bool:
    """True bila event yang sama sudah pernah diproses dalam jendela waktu."""
    if not event_key:
        return False
    ph = _placeholder()
    key = event_key[:80]

    def _op():
        with _cursor(commit=True) as cursor:
            date_filter, time_params = _time_ago_filter(
                "last_seen_at", ">=", window_minutes, "minutes", ph
            )
            cursor.execute(
                f"SELECT 1 FROM news_events WHERE event_key = {ph} AND {date_filter}",
                (key, *time_params),
            )
            if cursor.fetchone():
                cursor.execute(
                    f"UPDATE news_events SET updates = updates + 1, "
                    f"last_seen_at = CURRENT_TIMESTAMP WHERE event_key = {ph}",
                    (key,),
                )
                return True
            cursor.execute(f"DELETE FROM news_events WHERE event_key = {ph}", (key,))
            cursor.execute(
                f"INSERT INTO news_events (event_key, first_url, title) "
                f"VALUES ({ph}, {ph}, {ph})",
                (key, normalize_url(url), title[:300]),
            )
            return False

    return _run_db(_op, error_label="Gagal cek event", default=False)


# --- Query untuk command & ringkasan harian ---

def search_news(keyword: str, days: int = 7, limit: int = 5) -> list:
    ph = _placeholder()
    term = str(keyword or "").strip()
    if not term:
        return []

    def _read():
        date_filter, params = _time_ago_filter("v.created_at", ">=", days, "days", ph)
        like = f"%{term}%"
        operator = "ILIKE" if _using_postgres() else "LIKE"
        sql = (
            "SELECT v.title, v.article_url, v.sentiment, v.created_at "
            "FROM visited_news v LEFT JOIN analysis_cache ac "
            "ON ac.cache_key = v.article_url "
            f"WHERE {date_filter} AND (v.title {operator} {ph} OR ac.analysis {operator} {ph}) "
            f"ORDER BY v.created_at DESC LIMIT {int(limit)}"
        )
        with _cursor() as cursor:
            cursor.execute(sql, (*params, like, like))
            return [
                {
                    "title": row[0],
                    "url": row[1],
                    "sentiment": row[2],
                    "created_at": row[3],
                }
                for row in cursor.fetchall()
            ]

    return _run_db(_read, error_label="Gagal cari berita", default=[])


def get_chat_history(chat_id, limit: int = 5) -> list:
    ph = _placeholder()

    def _read():
        sql = (
            "SELECT n.article_url, n.status, n.created_at, "
            "COALESCE(v.title, n.article_url), v.sentiment "
            "FROM notification_log n LEFT JOIN visited_news v "
            "ON v.article_url = n.article_url "
            f"WHERE n.chat_id = {ph} ORDER BY n.created_at DESC, n.id DESC "
            f"LIMIT {int(limit)}"
        )
        with _cursor() as cursor:
            cursor.execute(sql, (str(chat_id),))
            return [
                {
                    "url": row[0],
                    "status": row[1],
                    "created_at": row[2],
                    "title": row[3],
                    "sentiment": row[4],
                }
                for row in cursor.fetchall()
            ]

    return _run_db(_read, error_label="Gagal baca riwayat", default=[])


def get_top_tickers(days: int = 7, limit: int = 5) -> list:
    ph = _placeholder()

    def _read():
        date_filter, params = _time_ago_filter("v.created_at", ">=", days, "days", ph)
        sql = (
            "SELECT ac.analysis FROM visited_news v "
            "JOIN analysis_cache ac ON ac.cache_key = v.article_url "
            f"WHERE {date_filter} AND v.sentiment IN ('BULLISH','BEARISH','NEUTRAL')"
        )
        with _cursor() as cursor:
            cursor.execute(sql, params)
            counts = Counter()
            for row in cursor.fetchall():
                try:
                    data = json.loads(row[0])
                except (TypeError, ValueError):
                    continue
                for ticker in data.get("impacted_stocks") or []:
                    counts[str(ticker).upper()] += 1
        return counts.most_common(limit)

    return _run_db(_read, error_label="Gagal baca top ticker", default=[])


def get_recent_news_since(hours: int = 24, limit: int = 15) -> list:
    ph = _placeholder()

    def _read():
        date_filter, params = _time_ago_filter("created_at", ">=", hours, "hours", ph)
        sql = (
            "SELECT title, article_url, sentiment, source, created_at "
            "FROM visited_news "
            f"WHERE {date_filter} AND sentiment IN ('BULLISH','BEARISH','NEUTRAL') "
            f"ORDER BY created_at DESC LIMIT {int(limit)}"
        )
        with _cursor() as cursor:
            cursor.execute(sql, params)
            return [
                {
                    "title": row[0],
                    "url": row[1],
                    "sentiment": row[2],
                    "source": row[3],
                    "created_at": row[4],
                }
                for row in cursor.fetchall()
            ]

    return _run_db(_read, error_label="Gagal baca berita terbaru", default=[])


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
        event_filter, event_params = _time_ago_filter(
            "created_at", "<", days, "days", ph
        )
        with _cursor(commit=True) as cursor:
            cursor.execute(f"DELETE FROM visited_news WHERE {date_filter}", params)
            cursor.execute(f"DELETE FROM notification_log WHERE {date_filter}", params)
            cursor.execute(f"DELETE FROM analysis_cache WHERE {date_filter}", params)
            cursor.execute(f"DELETE FROM news_events WHERE {event_filter}", event_params)

    _run_db(_delete, error_label="Gagal cleanup DB")
