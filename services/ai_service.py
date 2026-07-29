import json
import re
import time
from google import genai
from groq import Groq
from config.settings import GEMINI_API_KEY, GROQ_API_KEY

# Client Gemini
gemini_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

# Client Groq (Fallback Luar)
groq_client = Groq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None

GEMINI_MODELS = [
    'gemini-2.0-flash',
    # 'gemini-1.5-flash',
    # 'gemini-1.5-flash-8b'
]

def analyze_news_sentiment(title: str, summary: str = "") -> dict:
    prompt = f"""
Kamu adalah analis pasar saham profesional Indonesia (IHSG).
Analisis berita pasar modal berikut:
Judul: "{title}"
Ringkasan: "{summary}"

Tugasmu:
1. Tentukan sentimen berita (BULLISH, BEARISH, atau NEUTRAL).
2. Berikan 2 poin ringkasan paling krusial (maksimal 15 kata per poin).
3. Identifikasi sektor saham yang terdampak (misal: Perbankan, Energi, Tambang, Telekomunikasi, Otomotif, Konstruksi, dll).
4. Sebutkan daftar kode saham (ticker BEI/IDX) yang kemungkinan NAIK atau TURUN akibat berita ini (contoh: ["BBCA", "BBRI"] atau ["ADRO", "PTBA"]). Jika hanya berdampak ke indeks/makro umum, kosongkan array.
5. Tentukan efek ke saham tersebut: "POTENSI_NAIK", "POTENSI_TURUN", atau "NETRAL".

Berikan balasan HANYA dalam format JSON valid tanpa teks tambahan:
{{
  "sentiment": "BULLISH" | "BEARISH" | "NEUTRAL",
  "summary_points": ["poin 1", "poin 2"],
  "impacted_sector": "Nama Sektor",
  "impacted_stocks": ["TICKER1", "TICKER2"],
  "impact_type": "POTENSI_NAIK" | "POTENSI_TURUN" | "NETRAL"
}}
"""

    # 1. COBA MODEL-MODEL GEMINI TERLEBIH DAHULU
    if gemini_client:
        for model_name in GEMINI_MODELS:
            try:
                response = gemini_client.models.generate_content(
                    model=model_name,
                    contents=prompt
                )
                json_match = re.search(r'\{.*\}', response.text, re.DOTALL)
                if json_match:
                    return json.loads(json_match.group(0))
            except Exception as e:
                err_msg = str(e)
                if "429" in err_msg or "RESOURCE_EXHAUSTED" in err_msg:
                    print(f"[WARNING] Gemini {model_name} limit. Mengalihkan...")
                    continue
                else:
                    print(f"[WARNING] Gemini {model_name} error: {e}")
                    continue

    # 2. FALLBACK KE GROQ (LLAMA 3 / DEEPSEEK) JIKA GEMINI LIMIT/GAGAL
    if groq_client:
        print("[INFO] Memakai Groq (Llama-3) sebagai Fallback...")
        try:
            chat_completion = groq_client.chat.completions.create(
                messages=[
                    {"role": "system", "content": "You are a helpful assistant that responds strictly in JSON format."},
                    {"role": "user", "content": prompt}
                ],
                model="llama-3.3-70b-versatile",
                response_format={"type": "json_object"}
            )
            res_text = chat_completion.choices[0].message.content
            return json.loads(res_text)
        except Exception as e:
            print(f"[ERROR] Groq API Error: {e}")

    # 3. JIKA SEMUA PROVIDER GAGAL
    return {
        "sentiment": "NEUTRAL",
        "summary_points": ["Ringkasan otomatis gagal dimuat (Semua API limit)."],
        "urgency": "LOW"
    }