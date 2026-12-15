"""Стежить за новими оголошеннями про оренду квартир у Шептицькому (Червонограді)
і шле кожне нове в Telegram. Джерела: OLX, DOM.RIA, LUN (збирає OLX, DOM.RIA, rieltor.ua),
а також публічні телеграм-канали зі списку channels.txt.
"""
import hashlib
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
from bs4 import BeautifulSoup

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "uk-UA,uk;q=0.9",
}

OLX_BASE = "https://www.olx.ua"
OLX_URL = OLX_BASE + "/uk/nedvizhimost/kvartiry/dolgosrochnaya-arenda-kvartir/chervonograd/"
OLX_PARAMS = {
    "search[dist]": "10",
    "currency": "UAH",
    "search[order]": "created_at:desc",  # найновіші першими
}
LUN_URL = "https://lun.ua/rent/lviv/flats-sheptytskyi"
RIA_SEARCH = "https://dom.ria.com/node/searchEngine/v2/"
RIA_PARAMS = {
    "excludeSold": 1, "category": 1, "realty_type": 2, "operation": 3,  # довгострокова оренда квартир
    "state_id": 5, "city_ids": 309, "price_cur": 1, "wo_dupl": 1,
    "sort": "created_at", "limit": 20, "page": 0, "ch": "246_244",
}
RIA_VIEW = "https://dom.ria.com/realty/data/{id}?lang_id=4"
RIA_SITE = "https://dom.ria.com/uk/"

CHANNELS_FILE = Path("channels.txt")
# Пост з телеграм-каналу надсилається, лише якщо в тексті є одне з цих слів (без урахування регістру).
RENT_WORDS = ("оренд", "здам", "здаю", "здаєт", "здаєм")  # оренда/орендувати, здам, здаю, здається, здаємо

SEEN_FILE = Path("seen.json")
MAX_SEEN = 1500
MARK = "__seeded__:"

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

HEAT = {"individual": "індивідуальне", "centralized": "центральне", "no_heating": "немає"}


# ---------- загальне ----------

def get(url, retries=3, **kw):
    last = None
    for _ in range(retries):
        try:
            r = requests.get(url, headers=HEADERS, timeout=25, **kw)
            if r.status_code == 200:
                return r
            last = f"HTTP {r.status_code}"
        except requests.RequestException as e:
            last = str(e)
        time.sleep(2)
    raise RuntimeError(last)


def make_key(url):
    """Одне й те саме оголошення має однаковий ключ, звідки б воно не прийшло (напряму чи через LUN)."""
    m = re.search(r"-(ID[0-9A-Za-z]+)\.html", url)
    if "olx.ua" in url and m:
        return "olx:" + m.group(1)
    m = re.search(r"-(\d+)\.html", url)
    if "dom.ria.com" in url and m:
        return "ria:" + m.group(1)
    return url.split("?")[0]


def floor_text(floor, fcount):
    if not floor:
        return ""
    flag = ""
    if str(floor) == "1":
        flag = " ⚠️ перший"
    elif fcount and str(floor) == str(fcount):
        flag = " ⚠️ останній"
    return f"поверх {floor}/{fcount or '?'}{flag}"


def snippet(text, n=250):
    text = re.sub(r"\s+", " ", text.replace("\\n", " ").replace("\\", "")).strip()
    return text[:n] + "…" if len(text) > n else text


# ---------- джерела ----------

def src_olx(seen):
    soup = BeautifulSoup(get(OLX_URL, params=OLX_PARAMS).text, "html.parser")
    items = {}
    for card in soup.select('[data-cy="l-card"]'):
        a = card.find("a", href=re.compile(r"/d/"))
        if not a:
            continue
        url = a["href"].split("?")[0]
        if url.startswith("/"):
            url = OLX_BASE + url
        title = card.find(["h4", "h6"])
        price = card.select_one('[data-testid="ad-price"]')
        loc = card.select_one('[data-testid="location-date"]')
        items[make_key(url)] = {
            "key": make_key(url),
            "url": url,
            "title": title.get_text(" ", strip=True) if title else "Оголошення",
            "lines": [
                "💰 " + price.get_text(" ", strip=True) if price else "",
                "📍 " + loc.get_text(" ", strip=True) if loc else "",
                "🔗 olx.ua",
            ],
        }
    if not items:
        raise RuntimeError("OLX: на сторінці немає оголошень (блокування або змінилась верстка)")
    return list(items.values())


def src_domria(seen):
    ids = get(RIA_SEARCH, params=RIA_PARAMS).json().get("items", [])
    items = []
    for rid in ids:
        key = f"ria:{rid}"
        if key in seen:  # відоме оголошення, деталі не завантажуємо
            items.append({"key": key})
            continue
        try:
            d = get(RIA_VIEW.format(id=rid)).json()
        except Exception as e:
            print(f"[domria] деталі {rid}: {e}", file=sys.stderr)
            continue
        facts = []
        if d.get("price"):
            facts.append(f"{int(d['price']):,} {d.get('currency_type', 'грн')}".replace(",", " "))
        if d.get("rooms_count"):
            facts.append(f"{d['rooms_count']}-кімн.")
        ft = floor_text(d.get("floor"), d.get("floors_count"))
        if ft:
            facts.append(ft)
        where = ", ".join(x for x in (d.get("street_name_uk"), d.get("city_name_uk")) if x)
        lines = ["💰 " + " · ".join(facts) if facts else ""]
        if where:
            lines.append("📍 " + where)
        if d.get("description_uk"):
            lines.append("📝 " + snippet(d["description_uk"]))
        lines.append("🔗 dom.ria.com")
        items.append({
            "key": key,
            "url": RIA_SITE + d["beautiful_url"] if d.get("beautiful_url") else f"https://dom.ria.com/uk/realty-{rid}.html",
            "title": f"Оренда {d.get('rooms_count', '')}-кімн. квартири".replace(" -", " "),
            "lines": lines,
        })
    return items


def src_lun(seen):
    html = get(LUN_URL).text.replace('\\"', '"')
    starts = list(re.finditer(r'\{"id":(\d+),"urlRaw":"([^"]*)"', html))
    items = {}
    for k, m in enumerate(starts):
        end = starts[k + 1].start() if k + 1 < len(starts) else m.start() + 12000
        seg = html[m.start():min(end, m.start() + 12000)]

        def g(p, flags=0):
            r = re.search(p, seg, flags)
            return r.group(1) if r else None

        url = m.group(2)
        if not url:
            continue
        price, rooms = g(r'"price":(\d+)'), g(r'"roomCount":(\d+)')
        heat = g(r'"heatingSystemName":"?([^",]+)')
        site = g(r'"displayName":"([^"]+)"') or "lun.ua"
        text = g(r'"text":"(.*?)","isTextRewritten"', re.S) or ""

        facts = []
        if price:
            facts.append(f"{int(price):,} грн".replace(",", " "))
        if rooms:
            facts.append(f"{rooms}-кімн.")
        ft = floor_text(g(r'"floor":(\d+)'), g(r'"floorCount":(\d+)'))
        if ft:
            facts.append(ft)
        lines = ["💰 " + " · ".join(facts) if facts else ""]
        if heat and heat != "null":
            lines.append("🔥 опалення: " + HEAT.get(heat, heat))
        if text:
            lines.append("📝 " + snippet(text))
        if g(r'"isOwner":(\w+)') == "true":
            lines.append("👤 власник")
        lines.append("🔗 " + site)

        key = make_key(url)
        items[key] = {
            "key": key,
            "url": url,
            "title": g(r'"header":"([^"]*)"') or "Оголошення",
            "lines": lines,
        }
    if not items:
        raise RuntimeError("LUN: не знайдено оголошень (змінилась верстка?)")
    return list(items.values())


def channel_names():
    if not CHANNELS_FILE.exists():
        return []
    names = []
    for line in CHANNELS_FILE.read_text(encoding="utf-8").splitlines():
        line = line.split("#")[0].strip()
        line = re.sub(r"^(https?://)?(web\.telegram\.org/k/#|t\.me/(s/)?|@)", "", line)
        line = line.lstrip("@").strip("/ ")
        if line and line.lower() not in (n.lower() for n in names):
            names.append(line)
    return names


def src_channel(name):
    soup = BeautifulSoup(get(f"https://t.me/s/{name}", retries=2).text, "html.parser")
    posts = soup.select(".tgme_widget_message_wrap")
    if not posts:
        raise RuntimeError(f"Канал {name}: постів не знайдено (не публічний або не існує?)")
    items = {}
    for wrap in posts:
        msg = wrap.select_one(".tgme_widget_message")
        post = msg.get("data-post") if msg else None
        text_el = wrap.select_one(".tgme_widget_message_text")
        if not post or not text_el:
            continue
        text = text_el.get_text(" ", strip=True)
        if not any(w in text.lower() for w in RENT_WORDS):
            continue  # не оренда (продаж тощо), нам не потрібно
        # ключ за текстом: той самий пост у різних каналах надсилається лише раз
        norm = re.sub(r"[\W_]+", "", text.lower())[:300]
        key = "tg:" + hashlib.sha1(norm.encode()).hexdigest()[:14]
        items[key] = {
            "key": key,
            "url": f"https://t.me/{post}",
            "title": "✈️ @" + name,
            "lines": [text[:600] + ("…" if len(text) > 600 else "")],
        }
    return list(items.values())


# ---------- відправка і стан ----------

def send(text):
    for attempt in range(3):
        r = requests.post(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            data={"chat_id": CHAT_ID, "text": text},
            timeout=30,
        )
        if r.ok:
            return True
        print(f"Telegram помилка: {r.status_code} {r.text}", file=sys.stderr)
        if r.status_code == 429:  # ліміт Telegram: у групу не більше ~20 повідомлень на хвилину
            try:
                wait = int(r.json().get("parameters", {}).get("retry_after", 5))
            except Exception:
                wait = 5
            time.sleep(min(wait, 40) + 1)
            continue
        return False
    return False


def format_item(item):
    head = item["title"] if item["title"].startswith("✈️") else "🏠 " + item["title"]
    body = [l for l in item["lines"] if l]
    return "\n".join([head, *body, item["url"]])


def load_state():
    if SEEN_FILE.exists():
        return json.loads(SEEN_FILE.read_text(encoding="utf-8"))
    return None


def save_state(state):
    marks = [x for x in state if x.startswith(MARK)]
    rest = [x for x in state if not x.startswith(MARK)][-MAX_SEEN:]
    SEEN_FILE.write_text(json.dumps(marks + rest, ensure_ascii=False, indent=0), encoding="utf-8")


def run(fn, seen):
    try:
        return fn(seen), None
    except Exception as e:  # одне джерело впало, інші продовжують
        return None, e


def main():
    state = load_state()
    if state is None:
        state = []
    elif not any(x.startswith(MARK) for x in state):
        state.append(MARK + "olx")  # старий формат: OLX уже був підключений
    seen = set(state)

    sources = [("olx", src_olx), ("domria", src_domria), ("lun", src_lun)]
    # "tg2": після зміни фільтра канали підключаються заново (тихо), без потоку старих постів
    sources += [(f"tg2-{n}", (lambda s, n=n: src_channel(n))) for n in channel_names()]

    # усі джерела опитуємо паралельно, щоб вкластися в хвилину-дві
    with ThreadPoolExecutor(max_workers=8) as ex:
        futures = [(name, ex.submit(run, fn, set(seen))) for name, fn in sources]
        results = [(name, f.result()) for name, f in futures]

    ok_sources, report = 0, []
    for name, (items, err) in results:
        if err:
            print(f"[{name}] помилка: {err}", file=sys.stderr)
            continue
        ok_sources += 1

        if MARK + name not in seen:
            # перше підключення джерела: запам'ятовуємо наявне і не спамимо
            for it in items:
                if it["key"] not in seen:
                    state.append(it["key"])
                    seen.add(it["key"])
            state.append(MARK + name)
            seen.add(MARK + name)
            report.append(f"{name}: {len(items)}")
            save_state(state)
            continue

        def known(it):
            # перевіряємо і новий ключ, і повне посилання (так записував старий формат seen.json)
            return it["key"] in seen or it.get("url") in seen

        new = [it for it in items if it.get("url") and not known(it)]
        for it in reversed(new):  # старіші першими, найновіше останнім
            if known(it):  # те саме з іншого джерела вже надіслано
                continue
            if send(format_item(it)):
                state.append(it["key"])
                seen.add(it["key"])
                save_state(state)
            time.sleep(3)
        print(f"[{name}] на сторінці: {len(items)}, нових: {len(new)}")

    if report:
        send("✅ Підключено джерела, запам'ятав поточні оголошення (" + ", ".join(report)
             + "). Далі надсилатиму лише нові.")
    if ok_sources == 0:
        print("Жодне джерело не відповіло.", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
