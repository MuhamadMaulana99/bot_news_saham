import os
from dotenv import load_dotenv

# Load file .env jika ada (untuk development lokal)
load_dotenv()

# Telegram Credentials
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

# Gemini API Credential
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")

# Database Credential (PostgreSQL Supabase / SQLite Fallback)
DATABASE_URL = os.getenv("DATABASE_URL", "")

# RSS Feeds Target
RSS_FEEDS = [
    # 1. CNBC Indonesia Market (Tercepat untuk pergerakan pasar, makro, & Sentiment IHSG)
    {
        "source": "CNBC Indonesia Market", 
        "url": "https://www.cnbcindonesia.com/market/rss"
    },
    
    # 2. Kontan Investasi (Terlengkap untuk ulasan emiten, fundamental, & aksi korporasi)
    {
        "source": "Kontan Investasi", 
        "url": "https://rss.kontan.co.id/news/investasi"
    },
    
    # 3. Bisnis.com Market (Terkuat untuk analisis perbankan, regulasi, & laporan keuangan)
    {
        "source": "Bisnis.com Market", 
        "url": "https://market.bisnis.com/rss"
    }
]

# Web Target untuk Scraping Fallback (Non-RSS)
SCRAPE_TARGETS = [
    {
        "source": "Kontan Market",
        "url": "https://investasi.kontan.co.id/",
        "article_selector": "div.news-list article, ul.list-news li",
        "link_selector": "a",
        "title_selector": "h1, h2, h3, .title"
    }
]

# Kata Kunci Watchlist (Case Insensitive)
WATCHLIST_KEYWORDS = [
    # --- Corporate Action Konkret (Guncangan Likuiditas/Struktur) ---
    "rights issue", "private placement", "tender offer", "buyback",
    "stock split", "reverse stock split", "delisting", "relisting", 
    "suspensi", "unusual market activity", "uma", "akuisisi", "merger",
    
    # --- Kebijakan Bursa & Pengawasan (Impact Langsung ke Perdagangan) ---
    "papan pemantauan khusus", "fca", "full call auction",
    "auto rejection", "ara", "arb",
    
    # --- Indeks Global & Inflow/Outflow Asing ---
    "rebalancing", "msci", "ftse", "lq45", "idx30",
    
    # --- Makro & Kebijakan Suku Bunga (Big Catalyst) ---
    "fomc", "bi rate", "fed rate", "suku bunga", "inflasi",
    
    # --- Isu Spesifik / Risk Management ---
    "default", "gagal bayar", "pkpu", "pailit", "restrukturisasi utang"
]

EXCLUDE_KEYWORDS = [
    # --- Berita Edukasi / Non-Aksi Pasar ---
    "reksa dana", "reksadana", "tips", "cara", "pemula", "belajar",
    "simulasi", "kryptos", "crypto", "bitcoin",
    
    # --- Berita Perencanaan Keuangan / Life Style ---
    "gaji", "tabungan", "investasi bodong", "pinjol", "fintech"
]