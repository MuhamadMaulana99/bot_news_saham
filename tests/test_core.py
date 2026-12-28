"""Unit test untuk logika inti (tanpa perlu API/key jaringan).

Jalankan: python -m unittest discover -s tests -v
"""

import asyncio
import importlib
import logging
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import bot
import config.settings as settings
from fetchers import rss_fetcher
from database import db_handler
from services import ai_service, daily_briefing, http_client, telegram_commands
from services.analysis_schema import (
    build_event_key,
    extract_json_object,
    fallback_analysis,
    validate_analysis,
)
from services.date_utils import (
    format_waktu_indo,
    is_within_age,
    now_jakarta,
    parse_published,
)
from services.dedup import is_similar_title, title_fingerprint
from services.filters import contains_keyword, is_important_news
from services.json_store import load_json, save_json
from services import performance_tracker as pt
from services.metrics import Metrics
from services.performance_tracker import PerformanceTracker
from services.preferences import PreferenceStore
from services.retry import retry_call
from services.url_utils import absolute_url, normalize_url, title_key
from services.usage_tracker import UsageTracker


class DateUtilsTests(unittest.TestCase):
    def test_rfc2822_dikonversi_ke_utc(self):
        parsed = parse_published("Mon, 23 Nov 2026 03:00:00 GMT")
        self.assertEqual(parsed, datetime(2026, 11, 23, 3, tzinfo=timezone.utc))

    def test_tampilan_wib_benar(self):
        text = format_waktu_indo("Mon, 23 Nov 2026 03:00:00 GMT")
        self.assertIn("Senin, 23 November 2026", text)
        self.assertIn("10:00 WIB", text)

    def test_waktu_relatif(self):
        self.assertTrue(is_within_age("2 jam lalu", 24))
        self.assertFalse(is_within_age("2 hari lalu", 24))

    def test_tanggal_tidak_dikenal_ditolak(self):
        self.assertFalse(is_within_age("kemarin", 24))

    def test_berita_terlalu_lama_ditolak(self):
        old = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
        self.assertFalse(is_within_age(old, 24))


class UrlUtilsTests(unittest.TestCase):
    def test_normalisasi_url(self):
        url = "https://www.CNBCIndonesia.com/market/rss/?utm_source=x&id=1#frag"
        self.assertEqual(normalize_url(url), "https://cnbcindonesia.com/market/rss?id=1")

    def test_protocol_relative_link(self):
        self.assertEqual(
            absolute_url("//www.kontan.co.id/a", "https://investasi.kontan.co.id/"),
            "https://www.kontan.co.id/a",
        )

    def test_title_key(self):
        self.assertEqual(title_key("BI Rate Naik!"), title_key("bi-rate naik"))

    def test_normalisasi_url_mobile_amp_dan_param_tracking(self):
        self.assertEqual(
            normalize_url(
                "https://m.cnbcindonesia.com/market/artikel/amp/"
                "?utm_source=x&source=home&amp=1#frag"
            ),
            "https://cnbcindonesia.com/market/artikel",
        )


class DedupTests(unittest.TestCase):
    def test_judul_parafrase_dianggap_duplikat(self):
        first = title_fingerprint(
            "BBCA Bagikan Dividen Rp 10 per Saham - CNBC Indonesia"
        )
        second = title_fingerprint("Dividen BBCA Rp 10 per Saham")
        self.assertTrue(is_similar_title(first, second))

    def test_emiten_berbeda_bukan_duplikat(self):
        first = title_fingerprint("BBCA Bagi Dividen Rp 10 per Saham")
        second = title_fingerprint("BBRI Bagi Dividen Rp 10 per Saham")
        self.assertFalse(is_similar_title(first, second))

    def test_angka_berbeda_bukan_duplikat(self):
        first = title_fingerprint("7 Emiten Bagikan Dividen Ini Pekan Ini")
        second = title_fingerprint("10 Emiten Bagikan Dividen Ini Pekan Ini")
        self.assertFalse(is_similar_title(first, second))

    def test_judul_sumber_berbeda_tetapi_berita_sama(self):
        first = title_fingerprint(
            "BI Rate Naik, IHSG Berpotensi Tertekan - Kontan"
        )
        second = title_fingerprint("BI Rate Naik, IHSG Berpotensi Tertekan | Bisnis.com")
        self.assertTrue(is_similar_title(first, second))


class FilterTests(unittest.TestCase):
    def test_kata_kunci_bukan_substring(self):
        self.assertFalse(contains_keyword("sekarang", "ara"))
        self.assertTrue(contains_keyword("ARA saham X", "ara"))

    def test_katalis_diterima_walau_mengandung_kata_cara(self):
        self.assertTrue(is_important_news("Begini cara BI Rate naik", ""))

    def test_noise_ditolak(self):
        self.assertFalse(is_important_news("Panduan reksa dana untuk pemula", ""))
        self.assertFalse(is_important_news("Tips crypto bitcoin", ""))

    def test_pola_judul_dan_url_non_katalis_ditolak(self):
        self.assertFalse(is_important_news("Video: Arah IHSG 2027", "MSCI"))
        self.assertFalse(
            is_important_news("Dividen BBCA Rp 10", "", "https://x.com/video/1")
        )
        self.assertFalse(
            is_important_news(
                "Bursa Asia Melemah, Investor Cermati Inflasi dan The Fed", ""
            )
        )

    def test_keyword_lemah_di_ringkasan_saja_ditolak(self):
        self.assertFalse(
            is_important_news("Pasar Menunggu Data Baru", "Inflasi diperkirakan naik")
        )
        self.assertTrue(is_important_news("Inflasi Naik Tipis", "Data BPS"))


class AnalysisSchemaTests(unittest.TestCase):
    def test_validasi_memaksa_skema_konsisten(self):
        result = validate_analysis({
            "sentiment": "SANGAT BULLISH",
            "summary_points": ["a " * 20, "b", "c"],
            "impacted_sector": "Perbankan",
            "impacted_stocks": ["$bbca.jk", "INVALID", "BBRI"],
            "impact_type": " naik ",
        })
        self.assertEqual(result["sentiment"], "NEUTRAL")
        self.assertEqual(len(result["summary_points"]), 2)
        self.assertEqual(result["impacted_stocks"], ["BBCA", "BBRI"])
        self.assertEqual(result["impact_type"], "NETRAL")
        self.assertNotIn("urgency", result)

    def test_fallback_memiliki_kunci_sama(self):
        expected = set(validate_analysis({}).keys())
        self.assertTrue(expected.issubset(set(fallback_analysis().keys())))

    def test_ekstraksi_json_seimbang(self):
        text = 'penjelasan {"a": 1, "b": {"c": "}"}} teks tambahan {rusak'
        self.assertEqual(extract_json_object(text), {"a": 1, "b": {"c": "}"}})

    def test_field_baru_divalidasi(self):
        result = validate_analysis({
            "sentiment": "BULLISH",
            "summary_points": ["poin"],
            "impacted_stocks": ["bbca"],
            "impact_type": "POTENSI_NAIK",
            "importance": 9,
            "is_catalyst": "false",
            "event_type": "xe rights",
            "event_key": "bbca|dividen|2026",
        })
        self.assertEqual(result["importance"], 5)
        self.assertFalse(result["is_catalyst"])
        self.assertEqual(result["event_type"], "LAINNYA")
        self.assertEqual(result["event_key"], "BBCA|DIVIDEN|2026")
        self.assertEqual(build_event_key(result, "judul"), "BBCA|DIVIDEN|2026")

    def test_event_key_fallback_dari_ticker_dan_tipe(self):
        result = validate_analysis({
            "sentiment": "BULLISH",
            "impacted_stocks": ["BBCA", "BBRI"],
            "event_type": "DIVIDEN",
        })
        self.assertEqual(build_event_key(result, "judul"), "BBCA,BBRI|DIVIDEN")
        self.assertEqual(build_event_key({"event_type": "MAKRO"}, "judul"), "")
        self.assertEqual(
            build_event_key({"event_type": "LAINNYA", "impacted_stocks": ["BBCA"]}, "judul"),
            "",
        )


class PreferenceTests(unittest.TestCase):
    def test_preferensi_persisten(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "prefs.json")
            store = PreferenceStore(path)
            store.add_tickers("42", ["bbca", "BBRI", "bbca"])
            store.set_muted("42", True)
            store.set_digest("42", True)

            reloaded = PreferenceStore(path)
            prefs = reloaded.get("42")
            self.assertEqual(prefs["watchlist"], ["BBCA", "BBRI"])
            self.assertTrue(prefs["muted"])
            self.assertTrue(prefs["digest"])

            reloaded.remove_tickers("42", ["BBCA"])
            self.assertEqual(reloaded.get("42")["watchlist"], ["BBRI"])


class PerformanceTrackerTests(unittest.TestCase):
    def test_catatan_feedback_dan_ringkasan(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "performance.json")
            tracker = PerformanceTracker(path)
            analysis = {"sentiment": "BULLISH", "impact_type": "POTENSI_NAIK"}
            tracker.record("BBCA", analysis, "https://x.com/a", "BI Rate naik")
            self.assertIn("BENAR", tracker.add_feedback("BBCA", True))
            self.assertEqual(tracker.summary()["total"], 1)

            original = pt.PERFORMANCE_CHECK_HOURS
            pt.PERFORMANCE_CHECK_HOURS = -1
            try:
                due = tracker.due()
            finally:
                pt.PERFORMANCE_CHECK_HOURS = original
            self.assertEqual(len(due), 1)
            tracker.mark_checked(due[0], 2.5)
            self.assertEqual(tracker.summary()["priced_count"], 1)
            self.assertEqual(
                PerformanceTracker(path).summary()["feedback_accuracy"], 100.0
            )


class RetryTests(unittest.TestCase):
    def test_retry_sukses_setelah_gagal(self):
        attempts = {"count": 0}

        def flaky():
            attempts["count"] += 1
            if attempts["count"] < 2:
                raise RuntimeError("gagal sementara")
            return "ok"

        self.assertEqual(retry_call(flaky, retries=2, delay=0.01), "ok")
        self.assertEqual(attempts["count"], 2)


class MetricsTests(unittest.TestCase):
    def test_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            metrics = Metrics(os.path.join(folder, "metrics.json"))
            metrics.increment("processed")
            metrics.mark_error("contoh error")
            snapshot = metrics.snapshot()
            self.assertEqual(snapshot["counters"]["processed"], 1)
            self.assertEqual(snapshot["consecutive_failures"], 1)
            self.assertTrue(os.path.exists(os.path.join(folder, "metrics.json")))


class UsageTrackerTests(unittest.TestCase):
    def test_kuota_harian(self):
        with tempfile.TemporaryDirectory() as folder:
            tracker = UsageTracker(os.path.join(folder, "usage.json"))
            self.assertTrue(tracker.can_spend(1))
            tracker.spend()
            self.assertFalse(tracker.can_spend(1))
            self.assertEqual(UsageTracker(os.path.join(folder, "usage.json")).used_today(), 1)

    def test_kuota_token_dan_kompatibilitas_format_lama(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "usage.json")
            tracker = UsageTracker(path)
            tracker.spend()
            tracker.add_tokens(120)
            self.assertEqual(tracker.tokens_today(), 120)
            self.assertTrue(tracker.can_spend(10, token_limit=200))
            self.assertFalse(tracker.can_spend(10, token_limit=100))
            self.assertEqual(UsageTracker(path).tokens_today(), 120)

            legacy_day = now_jakarta().date().isoformat()
            save_json(path, {legacy_day: 2}, ensure_ascii=True)
            legacy = UsageTracker(path)
            self.assertEqual(legacy.used_today(), 2)
            self.assertEqual(legacy.tokens_today(), 0)


class JsonStoreTests(unittest.TestCase):
    def test_load_default_dan_save_atomic(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "sub", "data.json")
            self.assertEqual(load_json(path, {}), {})
            save_json(path, {"a": 1}, atomic=True)
            self.assertEqual(load_json(path, {}, expected_type=dict), {"a": 1})
            self.assertEqual(load_json(path, [], expected_type=list), [])
            self.assertFalse(os.path.exists(path + ".tmp"))


class HttpClientTests(unittest.TestCase):
    def test_retry_lalu_kembalikan_response(self):
        response = Mock()
        response.raise_for_status.return_value = None
        with patch.object(
            http_client.requests, "get", side_effect=[RuntimeError("timeout"), response]
        ) as get:
            result = http_client.http_get("https://example.com", retries=1, delay=0.01)
        self.assertIs(result, response)
        self.assertEqual(get.call_count, 2)


class RssFetcherTests(unittest.TestCase):
    RSS_SAMPLE = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel>
    <title>Google News</title>
    <link>https://news.google.com/</link>
    <description>test</description>
    <item>
    <title>Dividen BBCA Naik - KONTAN</title>
    <link>https://news.google.com/rss/articles/CBMiABC</link>
    <description>Ringkasan berita</description>
    <pubDate>Mon, 28 Dec 2026 01:00:00 GMT</pubDate>
    </item>
    </channel></rss>"""

    def _feed(self):
        return {
            "source": "Kontan Investasi",
            "url": "https://rss.kontan.co.id/news/investasi",
            "fallback_urls": ["https://news.google.com/rss/search?q=site%3Akontan.co.id"],
        }

    def test_primary_gagal_pakai_fallback_google_news(self):
        response = Mock(content=self.RSS_SAMPLE)
        with patch.object(rss_fetcher, "RSS_FEEDS", [self._feed()]), \
                patch.object(rss_fetcher, "http_get", side_effect=[RuntimeError("403"), response]) as get, \
                patch.dict(rss_fetcher._primary_failed_until, {}, clear=True):
            result = rss_fetcher.fetch_all_rss()

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["source"], "Kontan Investasi")
        self.assertEqual(result[0]["title"], "Dividen BBCA Naik - KONTAN")
        self.assertEqual(result[0]["url"], "https://news.google.com/rss/articles/CBMiABC")
        self.assertEqual(get.call_count, 2)

    def test_primary_dalam_cooldown_langsung_pakai_fallback(self):
        response = Mock(content=self.RSS_SAMPLE)
        side_effect = [RuntimeError("403"), response, response]
        with patch.object(rss_fetcher, "RSS_FEEDS", [self._feed()]), \
                patch.object(rss_fetcher, "RSS_PRIMARY_COOLDOWN_SECONDS", 3600), \
                patch.object(rss_fetcher, "http_get", side_effect=side_effect) as get, \
                patch.dict(rss_fetcher._primary_failed_until, {}, clear=True):
            first = rss_fetcher.fetch_all_rss()
            second = rss_fetcher.fetch_all_rss()

        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 1)
        self.assertEqual(get.call_count, 3)
        self.assertEqual(get.call_args_list[2].args[0], self._feed()["fallback_urls"][0])

    def test_primary_sukses_tidak_panggil_fallback(self):
        response = Mock(content=self.RSS_SAMPLE)
        with patch.object(rss_fetcher, "RSS_FEEDS", [self._feed()]), \
                patch.object(rss_fetcher, "http_get", return_value=response) as get, \
                patch.dict(rss_fetcher._primary_failed_until, {}, clear=True):
            result = rss_fetcher.fetch_all_rss()

        self.assertEqual(len(result), 1)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(get.call_args.args[0], self._feed()["url"])


class SettingsTests(unittest.TestCase):
    def tearDown(self):
        importlib.reload(settings)

    def test_chat_ids_kosong_fallback_ke_chat_id(self):
        with patch.dict(os.environ, {"TELEGRAM_CHAT_ID": "111", "TELEGRAM_CHAT_IDS": ""}):
            reloaded = importlib.reload(settings)
            self.assertEqual(reloaded.TELEGRAM_CHAT_IDS, ["111"])

    def test_chat_ids_prioritas_daftar(self):
        with patch.dict(
            os.environ, {"TELEGRAM_CHAT_ID": "111", "TELEGRAM_CHAT_IDS": "222, 333"}
        ):
            reloaded = importlib.reload(settings)
            self.assertEqual(reloaded.TELEGRAM_CHAT_IDS, ["222", "333"])


class AIServiceTests(unittest.TestCase):
    def setUp(self):
        classifier = patch.object(ai_service, "_classify_news", return_value=None)
        classifier.start()
        self.addCleanup(classifier.stop)

    @staticmethod
    def _valid():
        return {
            "sentiment": "bullish",
            "summary_points": ["poin 1", "poin 2"],
            "impacted_sector": "Perbankan",
            "impacted_stocks": ["bbca"],
            "impact_type": "potensi_naik",
        }

    def test_gemini_diprioritaskan(self):
        with patch.object(
            ai_service, "_gemini_analysis", return_value=self._valid()
        ), patch.object(ai_service, "_groq_analysis") as groq:
            result = ai_service.analyze_news_sentiment("judul", "ringkasan")
        self.assertEqual(result["sentiment"], "BULLISH")
        self.assertEqual(result["impacted_stocks"], ["BBCA"])
        groq.assert_not_called()

    def test_budget_habis_tidak_fallback_ke_groq(self):
        budget_error = fallback_analysis("AI_DAILY_BUDGET_EXCEEDED")
        with patch.object(
            ai_service, "_gemini_analysis", return_value=budget_error
        ), patch.object(ai_service, "_groq_analysis") as groq:
            result = ai_service.analyze_news_sentiment("judul", "ringkasan")
        self.assertEqual(result["error"], "AI_DAILY_BUDGET_EXCEEDED")
        groq.assert_not_called()

    def test_fallback_ke_groq(self):
        with patch.object(
            ai_service, "_gemini_analysis", return_value=None
        ), patch.object(ai_service, "_groq_analysis", return_value=self._valid()):
            result = ai_service.analyze_news_sentiment("judul", "ringkasan")
        self.assertEqual(result["impact_type"], "POTENSI_NAIK")

    def test_semua_provider_gagal(self):
        with patch.object(
            ai_service, "_gemini_analysis", return_value=None
        ), patch.object(ai_service, "_groq_analysis", return_value=None):
            result = ai_service.analyze_news_sentiment("judul", "ringkasan")
        self.assertEqual(result["error"], "ALL_AI_PROVIDERS_FAILED")

    def test_prompt_dibersihkan_dan_dipotong(self):
        prompt = ai_service.build_prompt(
            "Judul " + "x" * 500,
            "<p>Ringkasan &amp; teks</p>" + "y" * 2000,
        )
        self.assertNotIn("<p>", prompt)
        self.assertIn("Ringkasan & teks", prompt)
        self.assertLess(len(prompt), 2500)

    def test_classifier_menolak_berita_kurang_penting_tanpa_model_penuh(self):
        classification = {"is_catalyst": True, "importance": 1, "event_type": "LAINNYA"}
        with patch.object(ai_service, "_classify_news", return_value=classification), \
                patch.object(ai_service, "_gemini_analysis") as gemini, \
                patch.object(ai_service, "_groq_analysis") as groq:
            result = ai_service.analyze_news_sentiment("judul", "ringkasan")
        self.assertEqual(result["importance"], 1)
        self.assertNotIn("error", result)
        gemini.assert_not_called()
        groq.assert_not_called()

    def test_classifier_lolos_memanggil_model_penuh_dan_menggabungkan_field(self):
        classification = {"is_catalyst": True, "importance": 4, "event_type": "DIVIDEN"}
        with patch.object(ai_service, "_classify_news", return_value=classification), \
                patch.object(ai_service, "_gemini_analysis", return_value=self._valid()), \
                patch.object(ai_service, "_groq_analysis") as groq:
            result = ai_service.analyze_news_sentiment("judul", "ringkasan")
        self.assertEqual(result["importance"], 4)
        self.assertEqual(result["event_type"], "DIVIDEN")
        groq.assert_not_called()

    def test_classifier_budget_habis_langsung_berhenti(self):
        with patch.object(
            ai_service, "_classify_news", return_value={"error": "AI_DAILY_BUDGET_EXCEEDED"}
        ), patch.object(ai_service, "_gemini_analysis") as gemini:
            result = ai_service.analyze_news_sentiment("judul", "ringkasan")
        self.assertEqual(result["error"], "AI_DAILY_BUDGET_EXCEEDED")
        gemini.assert_not_called()


class BotTests(unittest.TestCase):
    def test_httpx_tidak_bocorkan_token_di_log(self):
        self.assertGreaterEqual(logging.getLogger("httpx").level, logging.WARNING)

    def test_init_db_dicoba_ulang_saat_gagal(self):
        with patch.object(bot.db, "init_db", side_effect=RuntimeError("db down")):
            self.assertFalse(asyncio.run(bot._ensure_db_initialized()))
        with patch.object(bot.db, "init_db") as init_db:
            self.assertTrue(asyncio.run(bot._ensure_db_initialized()))
            init_db.assert_called_once()

    def test_filter_menyimpan_status_filtered_tanpa_panggil_ai(self):
        async def run():
            seen_urls, seen_title_keys, seen_fps = set(), set(), []
            article = {
                "title": "Video: Arah IHSG 2027",
                "url": "https://example.com/video/1",
                "source": "Contoh",
                "summary": "",
                "published": "2026-12-28T01:00:00Z",
            }
            with patch.object(bot.db, "is_seen", return_value=False), patch.object(
                bot.db, "save_news"
            ) as save_news, patch.object(
                bot, "is_within_age", return_value=True
            ), patch.object(
                bot, "is_important_news", return_value=False
            ), patch.object(
                bot, "analyze_news_sentiment"
            ) as analyze:
                await bot._process_article(
                    article, seen_urls, seen_title_keys, seen_fps
                )
            save_news.assert_called_once_with(
                "https://example.com/video/1",
                "Video: Arah IHSG 2027",
                "Contoh",
                "FILTERED",
            )
            analyze.assert_not_called()

        asyncio.run(run())

    def test_cache_analisis_ai_dipakai_ulang(self):
        async def run():
            seen_urls, seen_title_keys, seen_fps = set(), set(), []
            article = {
                "title": "Dividen BBCA Rp 10 per Saham",
                "url": "https://example.com/berita/1",
                "source": "Contoh",
                "summary": "",
                "published": "2026-12-28T01:00:00Z",
            }
            cached = {
                "sentiment": "BULLISH",
                "summary_points": ["poin 1", "poin 2"],
                "impacted_sector": "Perbankan",
                "impacted_stocks": ["BBCA"],
                "impact_type": "POTENSI_NAIK",
            }
            original_delay = bot.ARTICLE_DELAY_SECONDS
            bot.ARTICLE_DELAY_SECONDS = 0
            try:
                with patch.object(bot.db, "is_seen", return_value=False), patch.object(
                    bot, "is_within_age", return_value=True
                ), patch.object(
                    bot, "is_important_news", return_value=True
                ), patch.object(
                    bot.db,
                    "get_cached_analysis",
                    return_value=dict(cached),
                ), patch.object(
                    bot.db, "save_cached_analysis"
                ) as save_cache, patch.object(
                    bot.db, "save_news"
                ), patch.object(
                    bot.db, "check_event_duplicate", return_value=False
                ), patch.object(
                    bot, "analyze_news_sentiment"
                ) as analyze, patch.object(
                    bot, "deliver", return_value=(1, 0, 0, 0)
                ):
                    await bot._process_article(
                        article, seen_urls, seen_title_keys, seen_fps
                    )
                analyze.assert_not_called()
                save_cache.assert_not_called()
            finally:
                bot.ARTICLE_DELAY_SECONDS = original_delay

        asyncio.run(run())


class DatabaseFeatureTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_cwd = os.getcwd()
        self._old_state = (
            db_handler.DATABASE_URL,
            db_handler._postgres_ok,
            db_handler._warned_fallback,
            db_handler._postgres_retry_at,
        )
        os.chdir(self._tmp.name)
        db_handler.DATABASE_URL = ""
        db_handler._postgres_ok = False
        db_handler._warned_fallback = False
        db_handler._postgres_retry_at = 0.0
        db_handler.init_db()

    def tearDown(self):
        (
            db_handler.DATABASE_URL,
            db_handler._postgres_ok,
            db_handler._warned_fallback,
            db_handler._postgres_retry_at,
        ) = self._old_state
        os.chdir(self._old_cwd)
        self._tmp.cleanup()

    def test_antrean_persisten(self):
        payload = {"article": {"title": "BBCA", "url": "https://x/a"}, "analysis": {"sentiment": "BULLISH"}}
        db_handler.enqueue_delivery("42", "https://x/a", "retry", payload, attempts=1)
        rows = db_handler.get_delivery_rows("retry")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["attempts"], 1)
        self.assertEqual(rows[0]["payload"]["article"]["title"], "BBCA")
        self.assertEqual(db_handler.queue_counts(), {"retry": 1})
        db_handler.update_delivery_attempt(rows[0]["id"], 2)
        self.assertEqual(db_handler.get_delivery_rows("retry")[0]["attempts"], 2)
        db_handler.delete_delivery(rows[0]["id"])
        self.assertEqual(db_handler.get_delivery_rows("retry"), [])

    def test_state_dan_event_cluster(self):
        self.assertIsNone(db_handler.get_state("kunci", None))
        db_handler.set_state("kunci", "nilai")
        self.assertEqual(db_handler.get_state("kunci"), "nilai")
        self.assertFalse(db_handler.check_event_duplicate("BBCA|DIVIDEN", "https://x/a", "a", 30))
        self.assertTrue(db_handler.check_event_duplicate("BBCA|DIVIDEN", "https://x/b", "b", 30))

    def test_search_history_top_dan_recent_news(self):
        db_handler.save_news("https://x/a", "BBCA Bagi Dividen", "CNBC", "QUEUED")
        db_handler.save_cached_analysis(
            "https://x/a", {"sentiment": "BULLISH", "impacted_stocks": ["BBCA"]}, False
        )
        db_handler.update_news_sentiment("https://x/a", "BULLISH")
        db_handler.save_news("https://x/b", "BBRI Rights Issue", "Kontan", "BEARISH")
        db_handler.save_cached_analysis(
            "https://x/b", {"sentiment": "BEARISH", "impacted_stocks": ["BBRI"]}, False
        )
        db_handler.save_notification_log("42", "https://x/a", "OK")

        self.assertEqual(db_handler.search_news("dividen")[0]["title"], "BBCA Bagi Dividen")
        self.assertEqual(db_handler.search_news("BBRI")[0]["title"], "BBRI Rights Issue")
        history = db_handler.get_chat_history("42")
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["title"], "BBCA Bagi Dividen")
        top = dict(db_handler.get_top_tickers(7, 5))
        self.assertEqual(top, {"BBCA": 1, "BBRI": 1})
        recent = db_handler.get_recent_news_since(24, 10)
        self.assertEqual(len(recent), 2)


class DailyBriefingTests(unittest.TestCase):
    def test_parse_dan_jadwal(self):
        self.assertEqual(daily_briefing.parse_briefing_time("08:15"), (8, 15))
        self.assertEqual(daily_briefing.parse_briefing_time("invalid"), (8, 0))
        now = now_jakarta().replace(hour=7, minute=59, second=0, microsecond=0)
        self.assertFalse(daily_briefing.is_briefing_due(now, None, "08:00"))
        now = now.replace(hour=8, minute=0)
        self.assertTrue(daily_briefing.is_briefing_due(now, None, "08:00"))
        self.assertFalse(
            daily_briefing.is_briefing_due(now, now.date().isoformat(), "08:00")
        )

    def test_build_briefing_escape_dan_konten(self):
        news = [{
            "title": "<b>BBCA</b> Bagi Dividen",
            "url": "https://x/a?x=1&y=2",
            "sentiment": "BULLISH",
            "source": "CNBC",
            "created_at": "2026-12-28 01:00:00",
        }]
        with patch.object(daily_briefing, "_price_change", return_value=1.25), \
                patch.object(daily_briefing.db, "get_recent_news_since", return_value=news):
            text = daily_briefing.build_briefing("42", {"watchlist": ["BBCA"]})
        self.assertIn("Ringkasan Pasar Pagi", text)
        self.assertIn("IHSG", text)
        self.assertIn("&lt;b&gt;BBCA&lt;/b&gt;", text)
        self.assertNotIn("<b>BBCA</b>", text)
        self.assertIn("$BBCA", text)


class TelegramCommandTests(unittest.TestCase):
    class _Message:
        def __init__(self):
            self.replies = []

        async def reply_text(self, text, parse_mode=None):
            self.replies.append(text)

    class _Chat:
        def __init__(self, chat_id):
            self.id = chat_id

    class _Update:
        def __init__(self, chat_id):
            self.effective_chat = TelegramCommandTests._Chat(chat_id)
            self.effective_message = TelegramCommandTests._Message()

    class _Context:
        def __init__(self, args=None):
            self.args = args or []

    def _run(self, coro):
        return asyncio.run(coro)

    def test_unauthorized_ditolak(self):
        update = self._Update(7)
        with patch.object(telegram_commands, "_ALLOWED_CHAT_IDS", {"42"}):
            self._run(telegram_commands.cmd_help(update, self._Context()))
        self.assertIn("tidak diizinkan", update.effective_message.replies[-1])

    def test_quota_command(self):
        update = self._Update(42)
        with patch.object(telegram_commands, "_ALLOWED_CHAT_IDS", {"42"}), \
                patch.object(telegram_commands.usage, "used_today", return_value=2), \
                patch.object(telegram_commands.usage, "tokens_today", return_value=1234):
            self._run(telegram_commands.cmd_quota(update, self._Context()))
        reply = update.effective_message.replies[-1]
        self.assertIn("Kuota AI", reply)
        self.assertIn("1,234", reply)
        self.assertIn("Reset: 00:00 WIB", reply)

    def test_cari_escape_html(self):
        update = self._Update(42)
        results = [{
            "title": "<b>BBCA</b> dividen",
            "url": "https://x/a?x=1&y=2",
            "sentiment": "BULLISH",
            "created_at": "2026-12-28 01:00:00",
        }]
        with patch.object(telegram_commands, "_ALLOWED_CHAT_IDS", {"42"}), \
                patch.object(telegram_commands.db, "search_news", return_value=results):
            self._run(telegram_commands.cmd_cari(update, self._Context(["BBCA"])))
        reply = update.effective_message.replies[-1]
        self.assertIn("&lt;b&gt;BBCA&lt;/b&gt;", reply)
        self.assertIn("x=1&amp;y=2", reply)

    def test_admin_denied_dan_broadcast(self):
        update = self._Update(42)
        with patch.object(telegram_commands, "_ADMIN_CHAT_IDS", {"99"}):
            self._run(telegram_commands.cmd_admin(update, self._Context()))
        self.assertIn("khusus admin", update.effective_message.replies[-1])

        admin_update = self._Update(99)
        with patch.object(telegram_commands, "_ADMIN_CHAT_IDS", {"99"}), \
                patch.object(telegram_commands, "TELEGRAM_CHAT_IDS", ["3"]), \
                patch.object(telegram_commands.preferences, "all", return_value={"1": {}, "2": {}}), \
                patch.object(telegram_commands, "send_message", return_value=True) as sender:
            self._run(telegram_commands.cmd_broadcast(admin_update, self._Context(["Halo", "<semua>"])))
        self.assertEqual(sender.call_count, 3)
        sent_text = sender.call_args[0][1]
        self.assertIn("&lt;semua&gt;", sent_text)
        self.assertIn("3 terkirim", admin_update.effective_message.replies[-1])


if __name__ == "__main__":
    unittest.main()
