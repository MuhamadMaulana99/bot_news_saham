"""Pengumuman BEI/IDX dengan pagination + fallback Google News RSS."""

import feedparser

from services.http_client import BROWSER_USER_AGENT, http_get
from services.url_utils import normalize_url

API_URL = "https://www.idx.co.id/primary/News/GetNews"
GOOGLE_IDX_RSS = (
    "https://news.google.com/rss/search?q=site:idx.co.id+OR+"
    "%22keterbukaan+informasi%22+site:idx.co.id&hl=id&gl=ID&ceid=ID:id"
)
HEADERS = {
    "User-Agent": BROWSER_USER_AGENT,
    "Referer": "https://www.idx.co.id/id/berita/pengumuman",
    "Accept": "application/json, text/plain, */*",
}
PAGES = 3
PAGE_SIZE = 10


def _fetch_page(page: int) -> list:
    response = http_get(
        API_URL,
        params={"indexFrom": page, "pageSize": PAGE_SIZE, "language": "id"},
        headers=HEADERS,
    )
    return response.json().get("Results", []) or []


def _fetch_google_feed() -> bytes:
    return http_get(GOOGLE_IDX_RSS, headers=HEADERS).content


def fetch_idx_announcements() -> list:
    idx_news = []

    # 1. API resmi BEI: ambil beberapa halaman agar tidak hanya 10 teratas
    for page in range(1, PAGES + 1):
        try:
            articles = _fetch_page(page)
        except Exception as exc:
            print(f"[WARNING] IDX API halaman {page} gagal: {exc}")
            break
        for art in articles:
            try:
                news_id = art.get("id")
                title = (art.get("title") or "").strip()
                if not title:
                    continue
                url = (
                    f"https://www.idx.co.id/id/berita/pengumuman/{news_id}"
                    if news_id
                    else "https://www.idx.co.id/id/berita/pengumuman"
                )
                idx_news.append({
                    "source": "BEI (IDX Official)",
                    "title": title,
                    "url": normalize_url(url),
                    "summary": art.get("summary") or title,
                    "published": art.get("publishedDate") or "",
                })
            except Exception as exc:
                print(f"[WARNING] Lewati entri IDX: {exc}")
        if not articles:
            break

    # 2. Fallback juga saat API sukses tapi hasilnya kosong
    if idx_news:
        return idx_news

    try:
        content = _fetch_google_feed()
        feed = feedparser.parse(content)
        for entry in feed.entries[:10]:
            idx_news.append({
                "source": "BEI (IDX Official)",
                "title": entry.get("title", "").strip(),
                "url": normalize_url(entry.get("link", "")),
                "summary": entry.get("summary") or entry.get("title", ""),
                "published": entry.get("published", ""),
            })
    except Exception as exc:
        print(f"[ERROR] Gagal fetch fallback IDX RSS: {exc}")
    return idx_news
