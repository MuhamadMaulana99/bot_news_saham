"""Filter katalis dengan pencocokan kata utuh (bukan substring) + tiering."""

import re
from functools import lru_cache
from urllib.parse import urlsplit

from config.settings import (
    EXCLUDE_KEYWORDS,
    EXCLUDE_TITLE_PATTERNS,
    EXCLUDE_URL_PATTERNS,
    WATCHLIST_KEYWORDS,
    WEAK_KEYWORDS,
)

_WEAK_SET = frozenset(kw.lower() for kw in WEAK_KEYWORDS)


@lru_cache(maxsize=None)
def _keyword_pattern(keyword: str):
    if not keyword:
        return None
    pattern = re.escape(keyword)
    if re.search(r"\w", keyword):
        pattern = r"(?<!\w)" + pattern + r"(?!\w)"
    return re.compile(pattern, re.IGNORECASE)


@lru_cache(maxsize=None)
def _compiled_pattern(pattern: str):
    return re.compile(pattern, re.IGNORECASE)


def contains_keyword(text: str, keyword: str) -> bool:
    pattern = _keyword_pattern((keyword or "").strip())
    return pattern is not None and pattern.search(text) is not None


def is_excluded_article(title: str, url: str = "") -> bool:
    """True bila judul/URL cocok pola non-katalis (video, rekap, opini, dll.)."""
    text = str(title or "")
    if any(_compiled_pattern(p).search(text) for p in EXCLUDE_TITLE_PATTERNS):
        return True
    path = urlsplit(str(url or "")).path
    return any(_compiled_pattern(p).search(path) for p in EXCLUDE_URL_PATTERNS)


def keyword_matches(title: str, summary: str = "") -> tuple[list, list]:
    text = f"{title or ''} {summary or ''}"
    strong = [kw for kw in WATCHLIST_KEYWORDS if contains_keyword(text, kw)]
    noise = [kw for kw in EXCLUDE_KEYWORDS if contains_keyword(text, kw)]
    return strong, noise


def is_important_news(title: str, summary: str = "", url: str = "") -> bool:
    matched, noise = keyword_matches(title, summary)
    if not matched or noise:
        return False
    if is_excluded_article(title, url):
        return False
    weak = [kw for kw in matched if kw.lower() in _WEAK_SET]
    strong = [kw for kw in matched if kw.lower() not in _WEAK_SET]
    if strong:
        return True
    # Hanya keyword lemah: harus muncul di judul, bukan cuma ringkasan
    return any(contains_keyword(title, kw) for kw in weak)
