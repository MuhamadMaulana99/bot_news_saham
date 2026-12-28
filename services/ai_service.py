"""Analisis sentimen AI: Gemini terlebih dahulu, fallback Groq, dengan validasi."""

import html
import logging
import re

from google import genai
from google.genai import types
from groq import Groq

from config.settings import (
    AI_DAILY_BUDGET,
    AI_DAILY_TOKEN_BUDGET,
    AI_MAX_OUTPUT_TOKENS,
    AI_MAX_RETRIES,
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


def build_prompt(title: str, summary: str = "") -> str:
    clean_title = _clean_prompt_text(title, AI_TITLE_MAX_CHARS)
    clean_summary = _clean_prompt_text(summary, AI_SUMMARY_MAX_CHARS)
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

Balas HANYA dengan satu objek JSON valid, tanpa teks/markdown tambahan:
{{
  "sentiment": "BULLISH",
  "summary_points": ["poin 1", "poin 2"],
  "impacted_sector": "Nama Sektor",
  "impacted_stocks": ["BBCA", "BBRI"],
  "impact_type": "POTENSI_NAIK"
}}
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


def _gemini_analysis(prompt: str) -> dict | None:
    client = _get_client("gemini")
    if not client:
        return None
    for model_name in GEMINI_MODELS:
        if not _spend_budget():
            return fallback_analysis("AI_DAILY_BUDGET_EXCEEDED")
        try:
            response = retry_call(
                lambda name=model_name: client.models.generate_content(
                    model=name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        max_output_tokens=AI_MAX_OUTPUT_TOKENS,
                        temperature=0,
                    ),
                ),
                retries=AI_MAX_RETRIES,
                delay=1.0,
            )
            usage.add_tokens(_gemini_tokens(response))
            result = extract_json_object(getattr(response, "text", ""))
            if result:
                logger.info("Analisis AI memakai Gemini %s", model_name)
                return result
        except Exception as exc:
            message = str(exc)
            if "429" in message or "RESOURCE_EXHAUSTED" in message:
                logger.warning("Gemini %s kena limit: %s", model_name, message[:200])
            else:
                logger.warning("Gemini %s error: %s", model_name, message[:200])
    return None


def _groq_analysis(prompt: str) -> dict | None:
    client = _get_client("groq")
    if not client:
        return None
    for model_name in GROQ_MODELS:
        if not _spend_budget():
            return fallback_analysis("AI_DAILY_BUDGET_EXCEEDED")
        try:
            completion = retry_call(
                lambda name=model_name: client.chat.completions.create(
                    messages=[
                        {
                            "role": "system",
                            "content": "You answer strictly with one valid JSON object.",
                        },
                        {"role": "user", "content": prompt},
                    ],
                    model=name,
                    response_format={"type": "json_object"},
                    max_tokens=AI_MAX_OUTPUT_TOKENS,
                    temperature=0,
                ),
                retries=AI_MAX_RETRIES,
                delay=1.0,
            )
            usage.add_tokens(_groq_tokens(completion))
            result = extract_json_object(completion.choices[0].message.content)
            if result:
                logger.info("Analisis AI memakai Groq %s", model_name)
                return result
        except Exception as exc:
            logger.warning("Groq %s error: %s", model_name, str(exc)[:200])
    return None


def analyze_news_sentiment(title: str, summary: str = "") -> dict:
    """Selalu mengembalikan dict dengan skema yang sama."""
    prompt = build_prompt(title, summary)
    for provider in (_gemini_analysis, _groq_analysis):
        result = provider(prompt)
        if result is not None:
            return validate_analysis(result)
    return fallback_analysis("ALL_AI_PROVIDERS_FAILED")
