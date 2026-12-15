import json
import os
import re
import sys
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup

BASE = "https://www.olx.ua"
SEARCH_URL = BASE + "/uk/nedvizhimost/kvartiry/dolgosrochnaya-arenda-kvartir/chervonograd/"
PARAMS = {
    "search[dist]": "10",
    "currency": "UAH",
    "search[order]": "created_at:desc",  # найновіші першими
}
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "uk-UA,uk;q=0.9",
}

SEEN_FILE = Path("seen.json")
MAX_SEEN = 1000

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]


def fetch_html():
    last_err = None
    for attempt in range(3):
        try:
            r = requests.get(SEARCH_URL, params=PARAMS, headers=HEADERS, timeout=30)
            if r.status_code == 200:
                return r.text
            last_err = f"HTTP {r.status_code}"
        except requests.RequestException as e:
            last_err = str(e)
        time.sleep(3)
    print(f"Не вдалося отримати сторінку OLX: {last_err}", file=sys.stderr)
    sys.exit(1)


def parse(html):
    soup = BeautifulSoup(html, "html.parser")
    items = {}
    for card in soup.select('[data-cy="l-card"]'):
        a = card.find("a", href=re.compile(r"/d/"))
        if not a:
            continue
        href = a["href"].split("?")[0]
        if href.startswith("/"):
            href = BASE + href
        title_el = card.find(["h4", "h6"])
        price_el = card.select_one('[data-testid="ad-price"]')
        loc_el = card.select_one('[data-testid="location-date"]')
        items[href] = {
            "url": href,
            "title": title_el.get_text(" ", strip=True) if title_el else "Оголошення",
            "price": price_el.get_text(" ", strip=True) if price_el else "",
            "loc": loc_el.get_text(" ", strip=True) if loc_el else "",
        }
    if not items:
        # запасний варіант: хоча б посилання
        for m in re.findall(r'href="(/d/uk/obyavlenie/[^"?]+)', html):
            url = BASE + m
            items[url] = {"url": url, "title": "Нове оголошення", "price": "", "loc": ""}
    return list(items.values())


def send(text):
    r = requests.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        data={"chat_id": CHAT_ID, "text": text},
        timeout=30,
    )
    if not r.ok:
        print(f"Telegram помилка: {r.status_code} {r.text}", file=sys.stderr)
    return r.ok


def load_seen():
    if SEEN_FILE.exists():
        return json.loads(SEEN_FILE.read_text(encoding="utf-8"))
    return None


def save_seen(seen):
    SEEN_FILE.write_text(
        json.dumps(seen[-MAX_SEEN:], ensure_ascii=False, indent=0), encoding="utf-8"
    )


def main():
    items = parse(fetch_html())
    if not items:
        print("На сторінці не знайдено оголошень (блокування або змінилась верстка).", file=sys.stderr)
        sys.exit(1)

    seen = load_seen()

    if seen is None:
        # перший запуск: запам'ятовуємо все, що вже є, і не спамимо
        save_seen([i["url"] for i in items])
        send(f"Бот запущено. Запам'ятав {len(items)} поточних оголошень. Далі надсилатиму лише нові.")
        return

    new = [i for i in items if i["url"] not in seen]
    for item in reversed(new):  # старіші спочатку, найновіше останнім
        lines = [f"🏠 {item['title']}"]
        if item["price"]:
            lines.append(f"💰 {item['price']}")
        if item["loc"]:
            lines.append(f"📍 {item['loc']}")
        lines.append(item["url"])
        if send("\n".join(lines)):
            seen.append(item["url"])
            save_seen(seen)
        time.sleep(1)

    print(f"Знайдено на сторінці: {len(items)}, нових: {len(new)}")


if __name__ == "__main__":
    main()
