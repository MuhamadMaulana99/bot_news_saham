"""Fetch RSS dengan timeout/retry dan perlindungan terhadap entri rusak."""

import feedparser

from config.settings import RSS_FEEDS
from services.http_client import http_get
from services.url_utils import normalize_url

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; BotNewsFeed/1.0; +https://github.com/)"
}


def fetch_all_rss() -> list:
    all_news = []
    for feed in RSS_FEEDS:
        try:
            content = http_get(feed["url"], headers=HEADERS).content
            parsed = feedparser.parse(content)
        except Exception as exc:
            print(f"[ERROR] Gagal fetch RSS {feed['source']}: {exc}")
            continue

        for entry in parsed.entries:
            # try per entri: satu entri rusak tidak menggugurkan feed seluruhnya
            try:
                published = entry.get("published") or entry.get("updated") or ""
                title = (entry.get("title") or "").strip()
                url = (entry.get("link") or "").strip()
                summary = entry.get("summary") or entry.get("description") or ""

                if not title or not url:
                    continue
                all_news.append({
                    "source": feed["source"],
                    "title": title,
                    "url": normalize_url(url),
                    "summary": str(summary).strip(),
                    "published": str(published).strip(),
                })
            except Exception as exc:
                print(f"[WARNING] Lewati entri RSS {feed['source']}: {exc}")
    return all_news
