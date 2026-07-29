import requests
from bs4 import BeautifulSoup
from datetime import datetime
from config.settings import SCRAPE_TARGETS

def scrape_all_sources():
    scraped_news = []
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
    }
    
    for target in SCRAPE_TARGETS:
        try:
            response = requests.get(target['url'], headers=headers, timeout=10)
            if response.status_code != 200:
                continue
                
            soup = BeautifulSoup(response.text, 'html.parser')
            articles = soup.select(target['article_selector'])
            
            for art in articles:
                link_tag = art.select_one(target['link_selector'])
                title_tag = art.select_one(target['title_selector'])
                time_tag = art.select_one('time, .date, .time')  # Mencari elemen tanggal
                
                if link_tag and title_tag:
                    url = link_tag.get('href', '')
                    if url.startswith('/'):
                        base_domain = "/".join(target['url'].split('/')[:3])
                        url = base_domain + url
                    
                    published_time = time_tag.get_text().strip() if time_tag else datetime.now().strftime("%Y-%m-%d %H:%M")
                    
                    scraped_news.append({
                        "source": target['source'],
                        "title": title_tag.get_text().strip(),
                        "url": url,
                        "summary": "",
                        "published": published_time
                    })
        except Exception as e:
            print(f"[ERROR] Gagal scrape {target['source']}: {e}")
            
    return scraped_news