import os
import asyncio
import threading
from datetime import datetime
from email.utils import parsedate_to_datetime
from http.server import HTTPServer, BaseHTTPRequestHandler

from fetchers.rss_fetcher import fetch_all_rss
from fetchers.web_scraper import scrape_all_sources
from fetchers.idx_fetcher import fetch_idx_announcements
from services.ai_service import analyze_news_sentiment
from services.telegram_service import send_news_notification
from database.db_handler import init_db, is_url_visited, save_news, cleanup_old_news
from config.settings import WATCHLIST_KEYWORDS, EXCLUDE_KEYWORDS


class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot News Feed is Live!")

def run_health_check_server():
    # Render otomatis menyediakan PORT via env, fallback ke 10000 jika lokal
    port = int(os.getenv("PORT", 10000))
    server = HTTPServer(('0.0.0.0', port), HealthCheckHandler)
    server.serve_forever()

# Jalankan server di background thread
threading.Thread(target=run_health_check_server, daemon=True).start()

def is_important_news(title: str, summary: str = "") -> bool:
    """Memeriksa apakah berita memenuhi syarat watchlist dan bebas kata kunci eksklusi."""
    text_content = f"{title} {summary}".lower()
    
    # 1. Abaikan jika mengandung kata kunci noise/edukasi
    if any(exclude in text_content for exclude in EXCLUDE_KEYWORDS):
        return False
        
    # 2. Hanya terima jika mengandung minimal satu kata kunci katalis
    if any(keyword in text_content for keyword in WATCHLIST_KEYWORDS):
        return True
        
    return False

def is_today_news(published_raw: str) -> bool:
    """Mengecek apakah berita diterbitkan dalam 24 jam terakhir (86400 detik)."""
    if not published_raw:
        return True  # Fallback: jika tidak ada info waktu, anggap baru
        
    try:
        dt_published = parsedate_to_datetime(published_raw)
        now = datetime.now(dt_published.tzinfo) if dt_published.tzinfo else datetime.now()
        
        # Cek apakah selisih waktu kurang dari atau sama dengan 24 jam
        time_difference = now - dt_published
        return time_difference.total_seconds() <= 86400
    except Exception as e:
        print(f"[WARNING] Gagal parsing tanggal berita '{published_raw}': {e}")
        return True

async def process_news():
    print("[INFO] Memeriksa berita terbaru...")
    
    # Gabungkan semua sumber berita
    news_items = fetch_all_rss() + scrape_all_sources() + fetch_idx_announcements()
    
    for article in news_items:
        url = article['url']
        title = article['title']
        summary = article.get('summary', '')
        published = article.get('published', '')
        
        # 1. Cek apakah URL berita sudah pernah dikirim
        if is_url_visited(url):
            continue
            
        # 2. Filter: Tolak berita yang tanggal rilisnya lebih dari 24 jam lalu
        if not is_today_news(published):
            # Simpan URL berita expired ke DB agar tidak diproses berulang
            save_news(url, title, article['source'], "EXPIRED")
            continue

        # 3. Filter: Cek kata kunci penting (Watchlist vs Exclude)
        if not is_important_news(title, summary):
            continue
            
        print(f"[INFO] Memproses berita baru (Hari Ini & High-Impact): {title}")
        
        # 4. Analisis berita dengan AI (Sentimen, Ringkasan, Sektor & Ticker)
        ai_result = analyze_news_sentiment(title, summary)
        
        # 5. Kirim Notifikasi ke Telegram
        await send_news_notification(article, ai_result)
        
        # 6. Simpan URL ke Database
        save_news(url, title, article['source'], ai_result.get('sentiment', 'NEUTRAL'))
        
        # Delay 4 detik untuk menjaga rate limit API AI
        await asyncio.sleep(4)

async def main():
    init_db()
    print("Bot Berita Saham Berhasil Dijalankan...")
    
    while True:
        try:
            await process_news()
            
            # Menghapus record database yang sudah lebih dari 7 hari
            cleanup_old_news(7)
            
        except Exception as e:
            print(f"[ERROR] Main loop error: {e}")
            
        # Interval pemeriksaan setiap 3 menit (180 detik)
        await asyncio.sleep(180)

if __name__ == "__main__":
    asyncio.run(main())