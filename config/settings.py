import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    # dotenv opsional: di produksi variabel sudah disuntikkan oleh platform
    pass


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_list(name: str, default: str = "") -> list:
    return [item.strip() for item in os.getenv(name, default).split(",") if item.strip()]


# --- Kredensial ---
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
TELEGRAM_CHAT_IDS = _env_list("TELEGRAM_CHAT_IDS") or _env_list("TELEGRAM_CHAT_ID")
TELEGRAM_ADMIN_IDS = (
    _env_list("TELEGRAM_ADMIN_IDS")
    or _env_list("TELEGRAM_CHAT_ID")
    or TELEGRAM_CHAT_IDS[:1]
)
ALERT_CHAT_ID = os.getenv("ALERT_CHAT_ID", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GEMINI_MODELS = _env_list(
    "GEMINI_MODELS",
    "gemini-3.5-flash-lite,gemini-3.5-flash,gemini-3.8-flash",
)
GROQ_MODELS = _env_list(
    "GROQ_MODELS",
    "openai/gpt-oss-20b,qwen/qwen3.8-27b",
)
DATABASE_URL = os.getenv("DATABASE_URL", "")

# --- Waktu & jadwal ---
TIMEZONE_NAME = os.getenv("TIMEZONE", "Asia/Jakarta")
FETCH_INTERVAL_SECONDS = _env_int("FETCH_INTERVAL_SECONDS", 180)
ARTICLE_DELAY_SECONDS = _env_float("ARTICLE_DELAY_SECONDS", 4)
NEWS_MAX_AGE_HOURS = _env_float("NEWS_MAX_AGE_HOURS", 24)
ACCEPT_UNKNOWN_DATE = _env_bool("ACCEPT_UNKNOWN_DATE", False)
QUIET_HOURS_START = _env_int("QUIET_HOURS_START", -1)  # -1 = nonaktif
QUIET_HOURS_END = _env_int("QUIET_HOURS_END", -1)
DIGEST_INTERVAL_HOURS = _env_float("DIGEST_INTERVAL_HOURS", 6)

# --- Jaringan & retry ---
HTTP_TIMEOUT_SECONDS = _env_float("HTTP_TIMEOUT_SECONDS", 10)
HTTP_RETRIES = _env_int("HTTP_RETRIES", 2)
RSS_PRIMARY_COOLDOWN_SECONDS = _env_int("RSS_PRIMARY_COOLDOWN_SECONDS", 1800)
AI_MAX_RETRIES = _env_int("AI_MAX_RETRIES", 2)
AI_DAILY_BUDGET = _env_int("AI_DAILY_BUDGET", 200)
AI_DAILY_TOKEN_BUDGET = _env_int("AI_DAILY_TOKEN_BUDGET", 250000)
AI_ERROR_RETRY_MINUTES = _env_int("AI_ERROR_RETRY_MINUTES", 60)
AI_MAX_OUTPUT_TOKENS = _env_int("AI_MAX_OUTPUT_TOKENS", 300)
AI_TITLE_MAX_CHARS = _env_int("AI_TITLE_MAX_CHARS", 200)
AI_SUMMARY_MAX_CHARS = _env_int("AI_SUMMARY_MAX_CHARS", 600)
AI_MIN_IMPORTANCE = _env_int("AI_MIN_IMPORTANCE", 3)
AI_DELIVER_NON_CATALYST = _env_bool("AI_DELIVER_NON_CATALYST", False)
AI_CLASSIFIER_ENABLED = _env_bool("AI_CLASSIFIER_ENABLED", True)
AI_CLASSIFIER_PROVIDER = os.getenv("AI_CLASSIFIER_PROVIDER", "groq").strip().lower()
AI_CLASSIFIER_MODELS = _env_list(
    "AI_CLASSIFIER_MODELS",
    "openai/gpt-oss-20b,qwen/qwen3.8-27b",
)
AI_CLASSIFIER_MAX_TOKENS = _env_int("AI_CLASSIFIER_MAX_TOKENS", 100)
NOTIFICATION_MAX_RETRIES = _env_int("NOTIFICATION_MAX_RETRIES", 3)
DB_RETRIES = _env_int("DB_RETRIES", 2)
DB_RECONNECT_INTERVAL_SECONDS = _env_int("DB_RECONNECT_INTERVAL_SECONDS", 60)

# --- Deduplikasi & event berita ---
DEDUP_LOOKBACK_HOURS = _env_int("DEDUP_LOOKBACK_HOURS", 48)
DEDUP_SIMILARITY_THRESHOLD = _env_float("DEDUP_SIMILARITY_THRESHOLD", 0.8)
EVENT_CLUSTER_WINDOW_MINUTES = _env_int("EVENT_CLUSTER_WINDOW_MINUTES", 30)

# --- Operasional ---
DB_CLEANUP_DAYS = _env_int("DB_CLEANUP_DAYS", 7)
DAILY_BRIEFING_ENABLED = _env_bool("DAILY_BRIEFING_ENABLED", True)
DAILY_BRIEFING_TIME = os.getenv("DAILY_BRIEFING_TIME", "08:00")
HEALTH_PORT = _env_int("PORT", 10000)
ENABLE_TELEGRAM_COMMANDS = _env_bool("ENABLE_TELEGRAM_COMMANDS", True)
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
PREFERENCES_FILE = os.getenv("PREFERENCES_FILE", "data/user_preferences.json")
METRICS_FILE = os.getenv("METRICS_FILE", "data/metrics.json")
USAGE_FILE = os.getenv("USAGE_FILE", "data/ai_usage.json")
DEFAULT_WATCHLIST = _env_list("STOCK_WATCHLIST")
SKIP_WEEKENDS = _env_bool("SKIP_WEEKENDS", False)

# --- Evaluasi performa rekomendasi ---
ENABLE_PRICE_CHECK = _env_bool("ENABLE_PRICE_CHECK", False)
PERFORMANCE_CHECK_HOURS = _env_float("PERFORMANCE_CHECK_HOURS", 24)
PERFORMANCE_FILE = os.getenv("PERFORMANCE_FILE", "data/performance.json")

# --- Sumber RSS ---
# fallback_urls dipakai otomatis saat URL utama gagal/403 (mis. IP VPS diblokir).
RSS_FEEDS = [
    {
        "source": "CNBC Indonesia Market",
        "url": "https://www.cnbcindonesia.com/market/rss",
    },
    {
        "source": "Kontan Investasi",
        "url": "https://rss.kontan.co.id/news/investasi",
        "fallback_urls": [
            "https://news.google.com/rss/search?q=site%3Akontan.co.id&hl=id&gl=ID&ceid=ID:id",
        ],
    },
    {
        "source": "Bisnis.com Market",
        "url": "https://market.bisnis.com/rss",
        "fallback_urls": [
            "https://news.google.com/rss/search?q=site%3Abisnis.com&hl=id&gl=ID&ceid=ID:id",
        ],
    },
]

# --- Target scraping fallback ---
# Scraping Kontan dinonaktifkan: situs aslinya 403 dari IP VPS dan beritanya
# sudah tercakup lewat fallback Google News RSS di atas.
SCRAPE_TARGETS = []

# --- Katalis yang di-incari (case insensitive, cocok kata utuh) ---
WATCHLIST_KEYWORDS = [
    # Aksi korporasi
    "rights issue", "right issue", "private placement", "tender offer", "buyback",
    "stock split", "reverse stock split", "delisting", "relisting",
    "suspensi", "unusual market activity", "uma", "akuisisi", "merger",
    "dividen", "rups", "ipo", "penawaran umum", "waran", "obligasi",
    # Kebijakan bursa & pengawasan
    "papan pemantauan khusus", "fca", "full call auction",
    "auto rejection", "ara", "arb",
    # Indeks global & aliran dana asing
    "rebalancing", "msci", "ftse", "lq45", "idx30",
    # Makro & suku bunga
    "fomc", "bi rate", "fed rate", "suku bunga", "inflasi",
    # Kinerja & risiko
    "laba bersih", "kinerja kuartal", "rating", "downgrade",
    "default", "gagal bayar", "pkpu", "pailit", "restrukturisasi utang",
    "phi", "phdm",
]

# Keyword lemah: hanya cukup bila muncul di judul (tidak cukup di ringkasan)
WEAK_KEYWORDS = [
    "rating", "obligasi", "waran", "ara", "arb", "uma", "fca",
    "inflasi", "suku bunga",
]

# --- Kata kunci noise (frasa spesifik agar tidak membuang berita penting) ---
EXCLUDE_KEYWORDS = [
    "reksa dana", "reksadana", "pemula", "belajar", "simulasi",
    "kripto", "crypto", "bitcoin", "investasi bodong", "pinjol",
    "literasi keuangan", "edukasi investasi",
    "tutorial", "webinar", "kelas", "iklan", "promo", "beasiswa",
    "lomba", "sejarah", "istilah",
]

# Pola judul yang biasanya bukan katalis (regex, case-insensitive)
EXCLUDE_TITLE_PATTERNS = [
    r"^\s*(video|foto|infografis|live)\b",
    r"\b(top gainers|top losers|market outlook|sepekan|pekan ini)\b",
    r"\brekomendasi saham\b",
    r"^\s*(cara|tips|kiat|prediksi|ulasan)\b",
    r"\b(cara|tips|kiat)\s+(investasi|beli|jual|main|trading|berinvestasi|memilih|menilai|menghitung)\b",
    r"\b(bursa asia|wall street)\b",
]

# Pola path URL yang biasanya artikel non-katalis
EXCLUDE_URL_PATTERNS = [
    r"/video(?:/|$)",
    r"/foto(?:/|$)",
    r"/infografis(?:/|$)",
    r"/opini(?:/|$)",
    r"/konsultasi(?:/|$)",
]
