"""Validasi & normalisasi keluaran AI agar skemanya selalu konsisten."""

import json
import re

VALID_SENTIMENTS = {"BULLISH", "BEARISH", "NEUTRAL"}
VALID_IMPACTS = {"POTENSI_NAIK", "POTENSI_TURUN", "NETRAL"}
_TICKER_RE = re.compile(r"^[A-Z0-9]{4,5}$")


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
    }
    error = raw.get("error")
    if error:
        result["error"] = str(error)
    return result


def filter_stocks_by_watchlist(analysis: dict, watchlist: list) -> list:
    if not watchlist:
        return list(analysis.get("impacted_stocks", []))
    allowed = {str(item).strip().upper() for item in watchlist}
    return [s for s in analysis.get("impacted_stocks", []) if s in allowed]
