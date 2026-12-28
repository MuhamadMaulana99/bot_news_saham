"""Analisis sentimen AI: klasifikasi murah -> analisis penuh (Gemini -> Groq)."""

import html
import logging
import re

from google import genai
from google.genai import types
from groq import Groq

from config.settings import (
    AI_CLASSIFIER_ENABLED,
    AI_CLASSIFIER_MAX_TOKENS,
    AI_CLASSIFIER_MODELS,
    AI_CLASSIFIER_PROVIDER,
    AI_DAILY_BUDGET,
    AI_DAILY_TOKEN_BUDGET,
    AI_MAX_OUTPUT_TOKENS,
    AI_MAX_RETRIES,
    AI_MIN_IMPORTANCE,
    AI_SUMMARY_MAX_CHARS,
    AI_TITLE_MAX_CHARS,
    GEMINI_API_KEY,
    GEMINI_MODELS,
    GROQ_API_KEY,
    GROQ_MODELS,
)
from services.analysis_schema import (
    extract_json_object,
    fallback_analysis,
    validate_analysis,
)
from services.retry import retry_call
from services.usage_tracker import usage

logger = logging.getLogger("bot.ai")

_CLIENTS = {
    "gemini": {
        "label": "Gemini",
        "api_key": GEMINI_API_KEY,
        "factory": genai.Client,
        "client": None,
        "checked": False,
    },
    "groq": {
        "label": "Groq",
        "api_key": GROQ_API_KEY,
        "factory": Groq,
        "client": None,
        "checked": False,
    },
}


def _get_client(name: str):
    entry = _CLIENTS[name]
    if not entry["checked"]:
        entry["checked"] = True
        if entry["api_key"]:
            try:
                entry["client"] = entry["factory"](api_key=entry["api_key"])
            except Exception as exc:
                logger.warning("Gagal init %s: %s", entry["label"], exc)
        else:
            logger.warning("%s_API_KEY kosong", name.upper())
    return entry["client"]


def _clean_prompt_text(value, limit: int) -> str:
    """Buang HTML/entity dan potong teks agar prompt tidak membengkak."""
    text = html.unescape(str(value or ""))
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def _clean_inputs(title: str, summary: str = "") -> tuple[str, str]:
    return (
        _clean_prompt_text(title, AI_TITLE_MAX_CHARS),
        _clean_prompt_text(summary, AI_SUMMARY_MAX_CHARS),
    )


def build_prompt(title: str, summary: str = "") -> str:
    clean_title, clean_summary = _clean_inputs(title, summary)
    ringkasan_line = f'\nRingkasan: "{clean_summary}"' if clean_summary else ""
    return f"""
Kamu adalah analis pasar saham profesional Indonesia (IHSG).
Analisis berita pasar modal berikut:
Judul: "{clean_title}"{ringkasan_line}

Tugasmu:
1. Tentukan sentimen berita (BULLISH, BEARISH, atau NEUTRAL).
2. Berikan 2 poin ringkasan paling krusial (maksimal 15 kata per poin).
3. Identifikasi sektor saham yang terdampak (misal: Perbankan, Energi, Tambang, Telekomunikasi).
4. Sebutkan daftar kode saham (ticker BEI/IDX) yang kemungkinan NAIK atau TURUN.
   Gunakan kode 4-5 huruf kapital. Jika hanya berdampak makro, kosongkan array.
5. Tentukan efeknya: "POTENSI_NAIK", "POTENSI_TURUN", atau "NETRAL".
6. Tentukan importance (1-5; 5 = sangat berdampak pada harga/saham, 1 = tidak penting).
7. Tentukan apakah berita ini katalis pasar (is_catalyst: true/false).
8. Tentukan event_type salah satu: DIVIDEN, RIGHTS_ISSUE, BUYBACK, AKUISISI_MERGER,
   KINERJA, RUPS, IPO, SUSPENSI, MAKRO, LAINNYA.
9. Bila mungkin isi event_key unik untuk event ini, mis. "BBCA|DIVIDEN|2026".

Balas HANYA dengan satu objek JSON valid, tanpa teks/markdown tambahan:
{{
  "sentiment": "BULLISH",
  "summary_points": ["poin 1", "poin 2"],
  "impacted_sector": "Nama Sektor",
  "impacted_stocks": ["BBCA", "BBRI"],
  "impact_type": "POTENSI_NAIK",
  "importance": 4,
  "is_catalyst": true,
  "event_type": "DIVIDEN",
  "event_key": "BBCA|DIVIDEN|2026"
}}
""".strip()


def build_classifier_prompt(title: str, summary: str = "") -> str:
    clean_title, clean_summary = _clean_inputs(title, summary)
    ringkasan_line = f'\nRingkasan: "{clean_summary}"' if clean_summary else ""
    return f"""
Klasifikasikan berita pasar modal Indonesia berikut secara singkat:
Judul: "{clean_title}"{ringkasan_line}

Balas HANYA satu objek JSON valid:
{{"is_catalyst": true, "importance": 4, "event_type": "DIVIDEN"}}

is_catalyst: true bila berita berpotensi menggerakkan saham/pasar (aksi korporasi,
kebijakan, kinerja emiten, makro penting); false bila tips, edukasi, rekap pasar biasa.
importance: 1 (tidak penting) sampai 5 (sangat penting).
event_type: salah satu DIVIDEN, RIGHTS_ISSUE, BUYBACK, AKUISISI_MERGER, KINERJA,
RUPS, IPO, SUSPENSI, MAKRO, LAINNYA.
""".strip()


def _spend_budget() -> bool:
    if not usage.can_spend(AI_DAILY_BUDGET):
        logger.warning("Kuota AI harian tercapai (%s)", AI_DAILY_BUDGET)
        return False
    if AI_DAILY_TOKEN_BUDGET > 0 and usage.tokens_today() >= AI_DAILY_TOKEN_BUDGET:
        logger.warning("Kuota token AI harian tercapai (%s)", AI_DAILY_TOKEN_BUDGET)
        return False
    usage.spend()
    return True


def _gemini_tokens(response) -> int:
    meta = getattr(response, "usage_metadata", None)
    if not meta:
        return 0
    total = getattr(meta, "total_token_count", None)
    if total:
        return int(total)
    return int(getattr(meta, "prompt_token_count", 0) or 0) + int(
        getattr(meta, "candidates_token_count", 0) or 0
    )


def _groq_tokens(completion) -> int:
    meta = getattr(completion, "usage", None)
    if not meta:
        return 0
    total = getattr(meta, "total_tokens", None)
    if total is not None:
        return int(total)
    return int(getattr(meta, "prompt_tokens", 0) or 0) + int(
        getattr(meta, "completion_tokens", 0) or 0
    )


def _request_gemini(client, model_name: str, prompt: str, max_tokens: int):
    response = retry_call(
        lambda: client.models.generate_content(
            model=model_name,
            contents=prompt,
            config=types.GenerateContentConfig(
                max_output_tokens=max_tokens,
                temperature=0,
            ),
        ),
        retries=AI_MAX_RETRIES,
        delay=1.0,
    )
    usage.add_tokens(_gemini_tokens(response))
    return getattr(response, "text", "")


def _request_groq(client, model_name: str, prompt: str, max_tokens: int):
    completion = retry_call(
        lambda: client.chat.completions.create(
            messages=[
                {
                    "role": "system",
                    "content": "You answer strictly with one valid JSON object.",
                },
                {"role": "user", "content": prompt},
            ],
            model=model_name,
            response_format={"type": "json_object"},
            max_tokens=max_tokens,
            temperature=0,
        ),
        retries=AI_MAX_RETRIES,
        delay=1.0,
    )
    usage.add_tokens(_groq_tokens(completion))
    return completion.choices[0].message.content


_PROVIDERS = {
    "gemini": (_request_gemini, "Gemini"),
    "groq": (_request_groq, "Groq"),
}


def _run_provider(provider: str, prompt: str, models: list, max_tokens: int):
    """Coba model berurutan; return (parsed_dict|None, budget_exceeded)."""
    client = _get_client(provider)
    if not client:
        return None, False
    request_fn, label = _PROVIDERS[provider]
    for model_name in models:
        if not _spend_budget():
            return None, True
        try:
            text = request_fn(client, model_name, prompt, max_tokens)
            result = extract_json_object(text)
            if result:
                logger.info("Analisis AI memakai %s %s", label, model_name)
                return result, False
        except Exception as exc:
            message = str(exc)
            if provider == "gemini" and ("429" in message or "RESOURCE_EXHAUSTED" in message):
                logger.warning("%s %s kena limit: %s", label, model_name, message[:200])
            else:
                logger.warning("%s %s error: %s", label, model_name, message[:200])
    return None, False


def _gemini_analysis(prompt: str) -> dict | None:
    result, budget_exceeded = _run_provider(
        "gemini", prompt, GEMINI_MODELS, AI_MAX_OUTPUT_TOKENS
    )
    if budget_exceeded:
        return fallback_analysis("AI_DAILY_BUDGET_EXCEEDED")
    return result


def _groq_analysis(prompt: str) -> dict | None:
    result, budget_exceeded = _run_provider(
        "groq", prompt, GROQ_MODELS, AI_MAX_OUTPUT_TOKENS
    )
    if budget_exceeded:
        return fallback_analysis("AI_DAILY_BUDGET_EXCEEDED")
    return result


def _classify_news(title: str, summary: str = "") -> dict | None:
    if not AI_CLASSIFIER_ENABLED:
        return None
    provider = AI_CLASSIFIER_PROVIDER if AI_CLASSIFIER_PROVIDER in _PROVIDERS else "groq"
    models = GEMINI_MODELS if provider == "gemini" else AI_CLASSIFIER_MODELS
    raw, budget_exceeded = _run_provider(
        provider,
        build_classifier_prompt(title, summary),
        models,
        AI_CLASSIFIER_MAX_TOKENS,
    )
    if budget_exceeded:
        return {"error": "AI_DAILY_BUDGET_EXCEEDED"}
    if not isinstance(raw, dict):
        return None
    cleaned = validate_analysis(raw)
    return {
        "is_catalyst": cleaned["is_catalyst"],
        "importance": cleaned["importance"],
        "event_type": cleaned["event_type"],
    }


def analyze_news_sentiment(title: str, summary: str = "") -> dict:
    """Selalu mengembalikan dict dengan skema yang sama."""
    classification = _classify_news(title, summary)
    if classification and classification.get("error"):
        return fallback_analysis(classification["error"])
    if classification is not None and (
        not classification["is_catalyst"]
        or classification["importance"] < AI_MIN_IMPORTANCE
    ):
        return validate_analysis({
            "sentiment": "NEUTRAL",
            "summary_points": ["Berita dinilai kurang penting / bukan katalis."],
            "impacted_sector": "Umum / Makro",
            "impacted_stocks": [],
            "impact_type": "NETRAL",
            "importance": classification["importance"],
            "is_catalyst": classification["is_catalyst"],
            "event_type": classification["event_type"],
            "event_key": "",
        })

    prompt = build_prompt(title, summary)
    for provider in (_gemini_analysis, _groq_analysis):
        result = provider(prompt)
        if result is None:
            continue
        if isinstance(result, dict):
            if classification:
                for key in ("importance", "is_catalyst", "event_type"):
                    if key not in result:
                        result[key] = classification[key]
            return validate_analysis(result)
    return fallback_analysis("ALL_AI_PROVIDERS_FAILED")
