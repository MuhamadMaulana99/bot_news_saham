import requests
import feedparser
from datetime import datetime

def fetch_idx_announcements():
    """Mengambil pengumuman & keterbukaan informasi IDX, dengan fallback ke Google News IDX jika terblokir 403."""
    url = "https://www.idx.co.id/primary/News/GetNews"
    params = {"indexFrom": 1, "pageSize": 10, "language": "id"}
    
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Referer": "https://www.idx.co.id/id/berita/pengumuman",
        "Accept": "application/json, text/plain, */*"
    }
    
    idx_news = []
    
    try:
        response = requests.get(url, params=params, headers=headers, timeout=5)
        
        # 1. Jika API IDX Berhasil (200 OK)
        if response.status_code == 200:
            data = response.json()
            articles = data.get("Results", [])
            for art in articles:
                news_id = art.get("id")
                title = art.get("title", "").strip()
                published_raw = art.get("publishedDate", "")
                article_url = f"https://www.idx.co.id/id/berita/pengumuman/{news_id}" if news_id else "https://www.idx.co.id/id/berita/pengumuman"
                
                if title:
                    idx_news.append({
                        "source": "BEI (IDX Official)",
                        "title": title,
                        "url": article_url,
                        "summary": art.get("summary", title),
                        "published": published_raw
                    })
            return idx_news

    except Exception as e:
        pass # Lanjut ke fallback jika gagal/timeout

    # 2. Fallback: Mengambil Keterbukaan Informasi BEI lewat Google News RSS jika API IDX 403 / Error
    try:
        google_idx_rss = "https://news.google.com/rss/search?q=site:idx.co.id+OR+%22keterbukaan+informasi%22+site:idx.co.id&hl=id&gl=ID&ceid=ID:id"
        feed = feedparser.parse(google_idx_rss)
        
        for entry in feed.entries[:5]:
            idx_news.append({
                "source": "BEI (IDX Official)",
                "title": entry.title,
                "url": entry.link,
                "summary": entry.get("summary", entry.title),
                "published": entry.get("published", "")
            })
    except Exception as e:
        print(f"[ERROR] Gagal fetch fallback IDX RSS: {e}")

    return idx_news