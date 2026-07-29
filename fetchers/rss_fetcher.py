import feedparser
from config.settings import RSS_FEEDS

def fetch_all_rss():
    all_news = []
    
    for feed in RSS_FEEDS:
        try:
            parsed = feedparser.parse(feed['url'])
            for entry in parsed.entries:
                # Ambil tanggal terbit jika ada, atau kosongkan
                published_time = entry.get("published", entry.get("updated", ""))
                
                news_item = {
                    "source": feed['source'],
                    "title": entry.get("title", "").strip(),
                    "url": entry.get("link", "").strip(),
                    "summary": entry.get("summary", "").strip(),
                    "published": published_time.strip()
                }
                if news_item["title"] and news_item["url"]:
                    all_news.append(news_item)
        except Exception as e:
            print(f"[ERROR] Gagal fetch RSS {feed['source']}: {e}")
            
    return all_news