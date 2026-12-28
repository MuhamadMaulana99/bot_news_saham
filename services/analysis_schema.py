"""Validasi & normalisasi keluaran AI agar skemanya selalu konsisten."""

import json
import re

VALID_SENTIMENTS = {"BULLISH", "BEARISH", "NEUTRAL"}
VALID_IMPACTS = {"POTENSI_NAIK", "POTENSI_TURUN", "NETRAL"}
VALID_EVENT_TYPES = {
    "DIVIDEN", "RIGHTS_ISSUE", "BUYBACK", "AKUISISI_MERGER", "KINERJA",
    "RUPS", "IPO", "SUSPENSI", "MAKRO", "LAINNYA",
}
_TICKER_RE = re.compile(r"^[A-Z0-9]{4,5}$")
_EVENT_KEY_RE = re.compile(r"[^A-Z0-9|_\-]+")


def extract_json_object(text: str) -> dict | None:
    """Ambil objek JSON pertama yang seimbang, bukan greedy sampai '}' terakhir."""
    if not isinstance(text, str):
        return None
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                try:
                    parsed = json.loads(text[start:index + 1])
                    return parsed if isinstance(parsed, dict) else None
                except (ValueError, TypeError):
                    return None
    return None


def fallback_analysis(reason: str = "AI_UNAVAILABLE") -> dict:
    return {
        "sentiment": "NEUTRAL",
        "summary_points": ["Analisis AI tidak tersedia."],
        "impacted_sector": "Umum / Makro",
        "impacted_stocks": [],
        "impact_type": "NETRAL",
        "importance": 3,
        "is_catalyst": True,
        "event_type": "LAINNYA",
        "event_key": "",
        "error": reason,
    }


def _clean_points(value) -> list:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    points = []
    for item in value[:2]:
        text = re.sub(r"\s+", " ", str(item).strip())
        if not text:
            continue
        words = text.split()
        if len(words) > 15:
            text = " ".join(words[:15]) + "..."
        points.append(text)
    return points or ["Ringkasan tidak tersedia."]


def _clean_stocks(value) -> list:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    stocks = []
    for item in value:
        ticker = re.sub(r"^(IDX:|\$)", "", str(item).strip().upper())
        ticker = re.sub(r"\.JK$", "", ticker)
        if _TICKER_RE.match(ticker) and ticker not in stocks:
            stocks.append(ticker)
        if len(stocks) == 8:
            break
    return stocks


def _clean_bool(value, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "ya"}:
            return True
        if lowered in {"false", "0", "no", "tidak"}:
            return False
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def _clean_importance(value) -> int:
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        return 3
    return max(1, min(5, number))


def _clean_event_type(value) -> str:
    text = re.sub(r"[\s\-]+", "_", str(value or "").strip().upper())
    return text if text in VALID_EVENT_TYPES else "LAINNYA"


def _clean_event_key(value) -> str:
    text = _EVENT_KEY_RE.sub("", str(value or "").strip().upper())
    return text[:80]


def validate_analysis(raw) -> dict:
    """Paksa hasil AI mengikuti kontrak data yang dipakai bot & Telegram."""
    if not isinstance(raw, dict):
        return fallback_analysis("INVALID_AI_RESPONSE")

    sentiment = str(raw.get("sentiment", "")).strip().upper()
    if sentiment not in VALID_SENTIMENTS:
        sentiment = "NEUTRAL"

    impact = str(raw.get("impact_type", "")).strip().upper()
    if impact not in VALID_IMPACTS:
        impact = "NETRAL"

    sector = re.sub(r"\s+", " ", str(raw.get("impacted_sector") or "Umum / Makro").strip())[:80]
    result = {
        "sentiment": sentiment,
        "summary_points": _clean_points(raw.get("summary_points")),
        "impacted_sector": sector or "Umum / Makro",
        "impacted_stocks": _clean_stocks(raw.get("impacted_stocks")),
        "impact_type": impact,
        "importance": _clean_importance(raw.get("importance", 3)),
        "is_catalyst": _clean_bool(raw.get("is_catalyst", True)),
        "event_type": _clean_event_type(raw.get("event_type", "LAINNYA")),
        "event_key": _clean_event_key(raw.get("event_key", "")),
    }
    error = raw.get("error")
    if error:
        result["error"] = str(error)
    return result


def build_event_key(analysis: dict, title: str = "") -> str:
    """Kunci event untuk clustering; kosong bila event tidak bisa diidentifikasi."""
    explicit = _clean_event_key(analysis.get("event_key", ""))
    if explicit:
        return explicit
    event_type = _clean_event_type(analysis.get("event_type", "LAINNYA"))
    if event_type == "LAINNYA":
        return ""
    stocks = analysis.get("impacted_stocks") or []
    if stocks:
        return f"{','.join(sorted(stocks[:2]))}|{event_type}"
    return ""


def filter_stocks_by_watchlist(analysis: dict, watchlist: list) -> list:
    if not watchlist:
        return list(analysis.get("impacted_stocks", []))
    allowed = {str(item).strip().upper() for item in watchlist}
    return [s for s in analysis.get("impacted_stocks", []) if s in allowed]
