# Bot News Feed Saham (IHSG)

Bot monitoring berita pasar modal Indonesia yang berjalan terus-menerus: mengumpulkan berita dari RSS, scraping, dan BEI, menyaring hanya katalis *high-impact*, menganalisisnya dengan AI (Gemini → fallback Groq), lalu mengirim notifikasi ke Telegram.

## Fitur Utama

- **Multi-sumber**: CNBC Indonesia Market (RSS), Kontan Investasi & Bisnis.com Market (RSS + fallback Google News RSS saat diblokir), pengumuman BEI/IDX (API + fallback Google News, 3 halaman).
- **Filter dua lapis**: hanya berita yang mengandung `WATCHLIST_KEYWORDS` (rights issue, BI Rate, M&A, PKPU, MSCI, dividen, dll.) dan tidak mengandung `EXCLUDE_KEYWORDS` (reksa dana, kripto, tipsdan sejenisnya). Pencocokan **kata utuh** agar `ara` tidak cocok dengan `sekarang`.
- **Filter umur berita** maksimal 24 jam dengan parsing RFC 2822, ISO 8601, format Indonesia, dan relatif (`2 jam lalu`).
- **Analisis AI**: sentimen (BULLISH/BEARISH/NEUTRAL), 2 poin ringkasan, sektor, ticker IDX, dan arah dampak. Gemini diprioritaskan, Groq sebagai fallback, kuota harian dibatasi.
- **Telegram**: HTML di-escape dengan benar, ikon sentimen, jam **WIB yang sebenarnya**, watchlist per chat, mode mute, mode digest, dan perintah interaktif.
- **Anti-duplikat**: URL dinormalisasi (membuang `utm_*`, `www.`, trailing slash) **dan** judul persis dicek di database.
- **Keandalan**: retry dengan exponential backoff untuk HTTP, AI, dan DB; notifikasi gagal dicoba ulang; `python-telegram-bot` opsional.
- **Observability**: endpoint `/health` (mengecek DB) dan `/metrics`, log terstruktur, alert Telegram saat error beruntun.
- **Personalisasi**: watchlist per chat, jeda notifikasi, mode digest, dan opsi lewati akhir pekan.
- **Evaluasi**: feedback akurasi AI via `/feedback` dan pelacakan perubahan harga pasca-notifikasi (opsional, Yahoo Finance).
- **Kualitas berita**: near-duplicate judul, event clustering (`EVENT_CLUSTER_WINDOW_MINUTES`), skor `importance` + `is_catalyst` dari AI, dan filter pola judul/URL non-katalis.
- **Hemat token AI**: classifier murah sebelum analisis penuh, cache hasil analisis di DB, batas token harian (`AI_DAILY_TOKEN_BUDGET`), reset kuota 00:00 WIB.
- **Andal**: antrean pengiriman persisten (quiet hours, digest, retry per chat), auto-recover PostgreSQL, graceful shutdown, allowlist command + HTML escape.
- **Ringkasan pasar pagi** jam 08:00 WIB (IHSG, watchlist, katalis 24 jam terakhir).
- **Fleksibel**: PostgreSQL (Supabase) dengan fallback SQLite lokal.

## Arsitektur

```
bot.py                    Orkestrasi, filter umur, health check, penjadwalan, antrean
config/settings.py        Semua konfigurasi dari environment variable
fetchers/
  rss_fetcher.py          RSS dengan timeout + retry + isolasi error per entri
  web_scraper.py          Scraping dengan selector per target, URL absolut via urljoin
  idx_fetcher.py          API BEI + pagination + fallback Google News
services/
  ai_service.py           Gemini → Groq, retry, kuota, ekstraksi JSON seimbang
  analysis_schema.py      Validasi skema output AI
  telegram_service.py     Format HTML aman + pengiriman + digest
  telegram_commands.py    Perintah /watch, /status, /mute, dll.
  date_utils.py           Parsing tanggal & konversi WIB
  url_utils.py            Normalisasi URL & dedup judul
  filters.py              Pencocokan keyword kata utuh
  preferences.py          Preferensi per chat (JSON)
  metrics.py              Counters & status
  performance_tracker.py  Feedback & evaluasi harga (opsional)
  usage_tracker.py        Kuota AI harian
  retry.py                Exponential backoff
database/db_handler.py    PostgreSQL/SQLite, dedup, log notifikasi, statistik
tests/test_core.py        Unit test logika inti
```

## Menjalankan Secara Lokal

```bash
pip install -r requirements.txt
cp .env.example .env
# isi kredensial di .env
python bot.py
```

Tanpa `DATABASE_URL`, bot memakai SQLite di `data/data_bot.db`.

## Variabel Environment

Lihat [`.env.example`](.env.example) untuk daftar lengkap. yang paling penting:

| Variabel | Fungsi |
|---|---|
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Kredensial notifikasi |
| `TELEGRAM_CHAT_IDS` | Daftar chat lain dipisah koma |
| `ALERT_CHAT_ID` | Tujuan alert error |
| `GEMINI_API_KEY`, `GROQ_API_KEY` | Penyedia AI (Gemini diprioritaskan) |
| `DATABASE_URL` | PostgreSQL Supabase; kosong = SQLite |
| `FETCH_INTERVAL_SECONDS` | Interval pengecekan (default 180) |
| `RSS_PRIMARY_COOLDOWN_SECONDS` | Lama feed RSS utama yang gagal dilewati sebelum dicoba lagi (default 1800) |
| `ARTICLE_DELAY_SECONDS` | Jeda antar artikel untuk rate limit AI (default 4) |
| `ACCEPT_UNKNOWN_DATE` | Terima berita tanpa tanggal (default `false`) |
| `QUIET_HOURS_START` / `QUIET_HOURS_END` | Jam jeda notifikasi WIB (`-1` = nonaktif) |
| `STOCK_WATCHLIST` | Watchlist global awal, mis. `BBCA,BBRI,TLKM` |
| `AI_DAILY_BUDGET` | Maksimal panggilan AI per hari (default 200) |
| `AI_DAILY_TOKEN_BUDGET` | Maksimal token AI per hari, 0 = nonaktif (default 250000) |
| `AI_CLASSIFIER_ENABLED` | Klasifikasi murah sebelum analisis penuh (default `true`) |
| `AI_MIN_IMPORTANCE` | Ambang importance minimal untuk dikirim (1-5, default 3) |
| `EVENT_CLUSTER_WINDOW_MINUTES` | Jendela penggabungan event sejenis (default 30) |
| `DAILY_BRIEFING_ENABLED` / `DAILY_BRIEFING_TIME` | Ringkasan pasar pagi (default `true` / `08:00` WIB) |
| `TELEGRAM_ADMIN_IDS` | Admin untuk `/admin` & `/broadcast` (default `TELEGRAM_CHAT_ID`) |
| `DB_RECONNECT_INTERVAL_SECONDS` | Interval coba balik ke PostgreSQL saat fallback (default 60) |
| `SKIP_WEEKENDS` | Lewati Sabtu/Minggu WIB (default `false`) |
| `ENABLE_PRICE_CHECK` | Cek harga historis Yahoo Finance (default `false`) |
| `PERFORMANCE_CHECK_HOURS` | Umur minimum rekomendasi sebelum dicek harga (default 24) |

Perubahan konfigurasi di `.env` tidak memengaruhi preferensi yang sudah tersimpan di `data/user_preferences.json`.

## Perintah Telegram

| Perintah | Fungsi |
|---|---|
| `/start`, `/help` | Sambutan & daftar perintah |
| `/watch BBCA BBRI` | Tambah ticker ke watchlist chat ini |
| `/unwatch BBCA` | Hapus ticker |
| `/watchlist` | Lihat watchlist, status mute/digest |
| `/mute`, `/unmute` | Jeda/aktifkan notifikasi |
| `/digest on\|off` | Kumpulkan berita jadi satu ringkasan |
| `/cari BBCA [hari]` | Cari berita tersimpan (judul/ticker/analisis) |
| `/riwayat [jumlah]` | Riwayat notifikasi terakhir chat ini |
| `/top [hari]` | Ticker paling sering dibahas + performa |
| `/quota` | Pemakaian panggilan & token AI hari ini (WIB) |
| `/status` | Statistik pemrosesan & kondisi DB |
| `/admin` | Info operasional, antrean, budget, error (khusus admin) |
| `/broadcast teks` | Kirim pengumuman ke semua chat dikenal (khusus admin) |
| `/feedback [TICKER] benar\|salah` | Nilai akurasi rekomendasi AI |
| `/performance` | Ringkasan akurasi & perubahan harga |

Watchlist kosong berarti semua berita katalis dikirim. Perintah aktif jika `python-telegram-bot` terpasang dan `ENABLE_TELEGRAM_COMMANDS=true`.

## Endpoint HTTP

| Path | Respons |
|---|---|
| `/` | `Bot News Feed is Live!` |
| `/health` | JSON status DB/Telegram; `503` jika DB bermasalah |
| `/metrics` | JSON counter pemrosesan, error terakhir, dll. |

## Deploy dengan Docker (VM/VPS)

File yang disediakan: `Dockerfile`, `.dockerignore`, `docker-compose.yml`, dan `deploy.sh`.

```bash
# di VM Linux, dari root project (berisi .env)
bash deploy.sh
# atau manual:
docker compose up -d --build
docker compose logs -f
curl http://127.0.0.1:10000/health
```

- `.env` tidak dimasukkan ke image; nilainya disuntikkan via `env_file` di `docker-compose.yml`.
- Folder `data/` di-mount ke container agar preferensi, metrics, usage, performance, dan SQLite fallback persisten.
- Health check hanya di-bind ke `127.0.0.1:10000`. Ubah mapping port di `docker-compose.yml` jika perlu diakses dari luar.
- Hentikan bot di tempat lain sebelum menjalankan container agar tidak terjadi konflik polling Telegram.
- Update kode: `docker compose up -d --build`.
- `deploy.sh` menginstall Docker jika belum ada, menyiapkan permission `data/`, build, jalan, lalu menunggu `/health`.

## Deploy ke Render

`render.yaml` sudah berisi blueprint **web service** dengan `healthCheckPath: /health`. Isi semua `envVars` bertanda `sync: false` di dashboard Render. `Procfile` (`worker: python bot.py`) tetap disediakan jika ingin deploy sebagai worker tanpa health check publik.

> `.env` berisi kredensial nyata dan **sudah ada di `.gitignore`**. Jangan commit file tersebut; putar kunci jika pernah terekspos.

## Test

```bash
python -m unittest discover -s tests -v
```

Test hanya memakai standard library dan tidak memanggil API eksternal.
