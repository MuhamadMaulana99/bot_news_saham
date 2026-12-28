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
from services import ai_service, http_client
from services.analysis_schema import (
    extract_json_object,
    fallback_analysis,
    validate_analysis,
)
from services.date_utils import format_waktu_indo, is_within_age, parse_published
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

            legacy_day = datetime.now(timezone.utc).date().isoformat()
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


if __name__ == "__main__":
    unittest.main()
