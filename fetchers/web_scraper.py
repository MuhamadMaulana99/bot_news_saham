"""Scraping HTML dengan selector per target dan URL yang selalu absolut."""

from bs4 import BeautifulSoup

from config.settings import SCRAPE_TARGETS
from services.http_client import BROWSER_USER_AGENT, http_get
from services.url_utils import absolute_url, normalize_url

HEADERS = {"User-Agent": BROWSER_USER_AGENT}


def scrape_all_sources() -> list:
    scraped_news = []
    for target in SCRAPE_TARGETS:
        try:
            html = http_get(target["url"], headers=HEADERS).text
            soup = BeautifulSoup(html, "html.parser")
        except Exception as exc:
            print(f"[ERROR] Gagal scrape {target['source']}: {exc}")
            continue

        for art in soup.select(target["article_selector"]):
            try:
                link_tag = art.select_one(target["link_selector"])
                title_tag = art.select_one(target["title_selector"])
                if not link_tag or not title_tag:
                    continue

                href = link_tag.get("href", "")
                url = normalize_url(absolute_url(href, target["url"]))
                if not url.startswith(("http://", "https://")):
                    continue

                time_tag = art.select_one(target.get("time_selector", "time, .date, .time"))
                published = ""
                if time_tag:
                    published = (
                        time_tag.get("datetime")
                        or time_tag.get("title")
                        or time_tag.get_text(" ", strip=True)
                        or ""
                    )

                scraped_news.append({
                    "source": target["source"],
                    "title": title_tag.get_text(" ", strip=True),
                    "url": url,
                    "summary": "",
                    "published": published,
                })
            except Exception as exc:
                print(f"[WARNING] Lewati artikel scrape {target['source']}: {exc}")
    return scraped_news
