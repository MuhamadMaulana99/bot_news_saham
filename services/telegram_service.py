import requests
from datetime import datetime
from email.utils import parsedate_to_datetime
from config.settings import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID

HARI_INDO = {
    "Monday": "Senin", "Tuesday": "Selasa", "Wednesday": "Rabu",
    "Thursday": "Kamis", "Friday": "Jumat", "Saturday": "Sabtu", "Sunday": "Minggu"
}

BULAN_INDO = {
    "January": "Januari", "February": "Februari", "March": "Maret",
    "April": "April", "May": "Mei", "June": "Juni",
    "July": "Juli", "August": "Agustus", "September": "September",
    "October": "Oktober", "November": "November", "December": "Desember"
}

def format_waktu_indo(raw_date_str: str) -> str:
    if not raw_date_str:
        dt = datetime.now()
    else:
        try:
            dt = parsedate_to_datetime(raw_date_str)
        except Exception:
            dt = datetime.now()

    hari_en = dt.strftime("%A")
    bulan_en = dt.strftime("%B")
    
    hari = HARI_INDO.get(hari_en, hari_en)
    bulan = BULAN_INDO.get(bulan_en, bulan_en)
    
    return f"{hari}, {dt.day} {bulan} {dt.year} | {dt.strftime('%H:%M')} WIB"


async def send_news_notification(article: dict, ai_analysis: dict):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("[WARNING] Telegram Credential belum disetting.")
        return

    sentiment = ai_analysis.get("sentiment", "NEUTRAL")
    sentiment_icon = "🟢" if sentiment == "BULLISH" else "🔴" if sentiment == "BEARISH" else "⚪"
    
    # Format poin ringkasan
    summary_points = ai_analysis.get("summary_points", [])
    formatted_summary = "\n".join([f"• {point}" for point in summary_points])
    
    # Data Sektor & Saham Terdampak
    sector = ai_analysis.get("impacted_sector", "Umum / Makro")
    stocks = ai_analysis.get("impacted_stocks", [])
    impact_type = ai_analysis.get("impact_type", "NETRAL")
    
    # Format Tampilan Saham Terdampak
    if stocks:
        stock_list_str = ", ".join([f"<b>${s}</b>" for s in stocks])
        impact_icon = "📈" if impact_type == "POTENSI_NAIK" else "📉" if impact_type == "POTENSI_TURUN" else "➖"
        stocks_info = f"🎯 <b>Sektor:</b> {sector}\n{impact_icon} <b>Emiten Terdampak ({impact_type.replace('_', ' ')}):</b> {stock_list_str}"
    else:
        stocks_info = f"🎯 <b>Sektor:</b> {sector}\n🌐 <b>Dampak:</b> Terasa ke Sentimen Indeks (IHSG)"

    waktu_formatted = format_waktu_indo(article.get("published", ""))

    # Template Pesan Telegram Baru
    caption = (
        f"📰 <b>[{sentiment} {sentiment_icon}]</b> <a href='{article['url']}'>{article['title']}</a>\n\n"
        f"📌 <b>Sumber:</b> {article['source']}\n"
        f"🕒 <b>Waktu:</b> {waktu_formatted}\n\n"
        f"{stocks_info}\n\n"
        f"💡 <b>Ringkasan AI:</b>\n"
        f"{formatted_summary}"
    )

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": caption,
        "parse_mode": "HTML",
        "disable_web_page_preview": False
    }

    try:
        response = requests.post(url, json=payload, timeout=10)
        if response.status_code != 200:
            print(f"[ERROR] Gagal kirim ke Telegram: {response.text}")
    except Exception as e:
        print(f"[ERROR] Exception saat kirim Telegram: {e}")