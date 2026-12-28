"""Fetch RSS dengan timeout/retry, fallback Google News, dan isolasi error per entri."""

import logging
import time

import feedparser

from config.settings import RSS_FEEDS, RSS_PRIMARY_COOLDOWN_SECONDS
from services.http_client import BROWSER_USER_AGENT, http_get
from services.url_utils import normalize_url

logger = logging.getLogger("fetcher.rss")

HEADERS = {"User-Agent": BROWSER_USER_AGENT}

# URL utama yang baru gagal tidak dicoba lagi sampai cooldown berakhir,
# supaya tidak terjadi retry 403/SSL berulang setiap siklus.
_primary_failed_until: dict[str, float] = {}


def _parse_feed(content: bytes, source: str) -> list:
    parsed = feedparser.parse(content)
    items = []
    seen_urls = set()
    for entry in parsed.entries:
        # try per entri: satu entri rusak tidak menggugurkan feed seluruhnya
        try:
            published = entry.get("published") or entry.get("updated") or ""
            title = (entry.get("title") or "").strip()
            url = normalize_url((entry.get("link") or "").strip())
            summary = entry.get("summary") or entry.get("description") or ""

            if not title or not url or url in seen_urls:
                continue
            seen_urls.add(url)
            items.append({
                "source": source,
                "title": title,
                "url": url,
                "summary": str(summary).strip(),
                "published": str(published).strip(),
            })
        except Exception as exc:
            logger.warning("Lewati entri RSS %s: %s", source, exc)
    return items


def _fetch_feed(feed: dict) -> list:
    source = feed["source"]
    primary = feed["url"]
    fallback_urls = list(feed.get("fallback_urls") or [])
    now = time.monotonic()
    in_cooldown = _primary_failed_until.get(primary, 0.0) > now

    if not in_cooldown:
        try:
            content = http_get(primary, headers=HEADERS).content
            _primary_failed_until.pop(primary, None)
            return _parse_feed(content, source)
        except Exception as exc:
            if not fallback_urls:
                logger.error("Gagal fetch RSS %s: %s", source, exc)
                return []
            _primary_failed_until[primary] = now + RSS_PRIMARY_COOLDOWN_SECONDS
            logger.warning(
                "RSS %s gagal (%s); beralih ke fallback Google News selama %ss",
                source,
                exc,
                RSS_PRIMARY_COOLDOWN_SECONDS,
            )

    for fallback_url in fallback_urls:
        try:
            content = http_get(fallback_url, headers=HEADERS).content
            return _parse_feed(content, source)
        except Exception as exc:
            logger.warning("Fallback RSS %s gagal: %s", source, exc)

    if in_cooldown:
        logger.error("Gagal fetch RSS %s: semua sumber gagal", source)
    return []


def fetch_all_rss() -> list:
    all_news = []
    for feed in RSS_FEEDS:
        all_news.extend(_fetch_feed(feed))
    return all_news
