"""Parsing tanggal dari berbagai format sumber dan format tampilan WIB."""

import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

from config.settings import ACCEPT_UNKNOWN_DATE, NEWS_MAX_AGE_HOURS, TIMEZONE_NAME

try:
    JAKARTA_TZ = ZoneInfo(TIMEZONE_NAME)
except Exception:
    JAKARTA_TZ = timezone(timedelta(hours=7))

HARI_INDO = {
    "Monday": "Senin", "Tuesday": "Selasa", "Wednesday": "Rabu",
    "Thursday": "Kamis", "Friday": "Jumat", "Saturday": "Sabtu", "Sunday": "Minggu",
}

BULAN_INDO = {
    "January": "Januari", "February": "Februari", "March": "Maret",
    "April": "April", "May": "Mei", "June": "Juni",
    "July": "Juli", "August": "Agustus", "September": "September",
    "October": "Oktober", "November": "November", "December": "Desember",
}

_RELATIVE = re.compile(
    r"(\d+)\s*(detik|second|menit|minute|jam|hour|hari|day)", re.IGNORECASE
)
_UNIT_SECONDS = {
    "detik": 1, "second": 1,
    "menit": 60, "minute": 60,
    "jam": 3600, "hour": 3600,
    "hari": 86400, "day": 86400,
}

_indo_formats = [
    "%d %B %Y %H:%M", "%d %B %Y", "%d %b %Y %H:%M", "%d %b %Y",
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
    "%d/%m/%Y %H:%M", "%d/%m/%Y",
]


def _to_utc(dt: datetime, naive_tz=timezone.utc) -> datetime:
    """Samakan timezone; datetime tanpa tz diasumsikan UTC (atau naive_tz)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=naive_tz)
    return dt.astimezone(timezone.utc)


def parse_published(raw) -> datetime | None:
    """Kembalikan datetime UTC-aware, atau None bila tidak bisa diparsing."""
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None

    relative = _RELATIVE.search(text)
    if relative:
        amount = int(relative.group(1))
        unit = relative.group(2).lower()
        return datetime.now(timezone.utc) - timedelta(seconds=amount * _UNIT_SECONDS[unit])

    try:
        return _to_utc(parsedate_to_datetime(text))
    except (ValueError, TypeError, IndexError):
        pass

    try:
        return _to_utc(datetime.fromisoformat(text.replace("Z", "+00:00")))
    except ValueError:
        pass

    for fmt in _indo_formats:
        try:
            # Tanggal lokal Indonesia tanpa tz diasumsikan WIB
            return _to_utc(datetime.strptime(text, fmt), JAKARTA_TZ)
        except ValueError:
            continue
    return None


def is_within_age(raw, max_age_hours: float | None = None) -> bool:
    """Berita harus punya tanggal valid dan tidak lebih tua dari batas umur."""
    if max_age_hours is None:
        max_age_hours = NEWS_MAX_AGE_HOURS
    published = parse_published(raw)
    if published is None:
        return ACCEPT_UNKNOWN_DATE
    age = (datetime.now(timezone.utc) - published).total_seconds()
    # Toleransi 1 jam untuk skew jam server sumber (berita dari masa depan)
    return -3600 <= age <= max_age_hours * 3600


def format_waktu_indo(raw="") -> str:
    """Tampilkan waktu dalam WIB yang benar (bukan UTC diberi label WIB)."""
    dt = parse_published(raw) or datetime.now(timezone.utc)
    local = dt.astimezone(JAKARTA_TZ)
    hari = HARI_INDO.get(local.strftime("%A"), local.strftime("%A"))
    bulan = BULAN_INDO.get(local.strftime("%B"), local.strftime("%B"))
    return f"{hari}, {local.day} {bulan} {local.year} | {local.strftime('%H:%M')} WIB"


def now_jakarta() -> datetime:
    return datetime.now(timezone.utc).astimezone(JAKARTA_TZ)
