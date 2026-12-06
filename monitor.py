"""Send Telegram alerts about new long-term flat rentals in Minsk (Kufar + Realt.by).

Run once per check (GitHub Actions does this every few minutes):
    python monitor.py

Settings come from environment variables or a local .env file:
    TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, MAX_PRICE_BYN (default 1205)

Without a Telegram token, messages are printed to the console instead.
"""

import argparse
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)
MINSK_TOWN_UUID = "4cb07174-7b00-11eb-8943-0cc47adabd66"  # Realt.by id of Minsk
CURRENCY_BYN = "933"  # Realt.by currency codes
CURRENCY_USD = "840"
SEEN_LIMIT = 1000  # how many listing ids to remember per site
ALERT_AFTER = timedelta(minutes=30)  # warn in Telegram if a site keeps failing this long


# --------------------------------------------------------------------------- helpers

def load_dotenv(path):
    """Minimal .env reader so local runs need no extra packages."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def http_get(url, accept="text/html"):
    request = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": accept,
        "Accept-Language": "ru-RU,ru;q=0.9",
    })
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8")


def to_number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


# --------------------------------------------------------------------------- sources

def fetch_kufar(max_price):
    params = {
        "cat": "1010",  # flats
        "typ": "let",  # long-term rent (daily rent is a separate section)
        "gtsy": "country-belarus~province-minsk~locality-minsk",
        "cur": "BYN",
        "prc": f"r:0,{max_price * 100}",  # Kufar prices are in kopecks
        "sort": "lst.d",  # newest first
        "size": "200",  # covers every matching listing, so bumped old ads are known too
        "lang": "ru",
    }
    url = ("https://api.kufar.by/search-api/v2/search/rendered-paginated?"
           + urllib.parse.urlencode(params, safe=":,~"))
    data = json.loads(http_get(url, accept="application/json"))
    if "ads" not in data:
        raise RuntimeError("unexpected Kufar response (no 'ads' field)")

    listings = []
    for ad in data["ads"]:
        ad_params = {p.get("p"): p for p in ad.get("ad_parameters", [])}
        account = {p.get("p"): p.get("v") for p in ad.get("account_parameters", [])}
        metro = ad_params.get("metro", {}).get("vl")
        if isinstance(metro, list):
            metro = ", ".join(str(m) for m in metro)
        listings.append({
            "id": str(ad["ad_id"]),
            "url": ad.get("ad_link") or f"https://re.kufar.by/vi/{ad['ad_id']}",
            "price_byn": to_number(ad.get("price_byn")) / 100,
            "price_usd": to_number(ad.get("price_usd")) / 100,
            "address": account.get("address") or ad.get("subject") or "",
            "rooms": ad_params.get("rooms", {}).get("v"),
            "area": ad_params.get("size", {}).get("v"),
            "metro": metro,
        })
    return listings


def realt_address(obj):
    """'Якубова ул., 2 корп. 1, Минск' instead of Realt's raw 'Минск Якубова ул. 2 1'."""
    street = obj.get("streetName")
    if not street:
        return obj.get("address") or obj.get("title") or ""
    house = str(obj.get("houseNumber") or "")
    if house and obj.get("buildingNumber"):
        house += f" корп. {obj['buildingNumber']}"
    return ", ".join(part for part in (street, house, obj.get("townName")) if part)


def fetch_realt(max_price, pages=1):
    listings = []
    for page in range(1, pages + 1):
        params = {
            "addressV2": json.dumps([{"townUuid": MINSK_TOWN_UUID}], separators=(",", ":")),
            "priceTo": max_price,
            "priceType": CURRENCY_BYN,
            "sortType": "createdAt",  # newest first
            "page": page,
        }
        page_html = http_get("https://realt.by/rent/flat-for-long/?" + urllib.parse.urlencode(params))
        match = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page_html, re.S)
        if not match:
            raise RuntimeError("Realt.by page structure changed (no __NEXT_DATA__)")
        props = json.loads(match.group(1))["props"]["pageProps"]
        if str(props.get("objectListingFilters", {}).get("priceTo")) != str(max_price):
            raise RuntimeError("Realt.by ignored the price filter (URL format changed?)")

        objects = props.get("objects") or []
        for obj in objects:
            rates = obj.get("priceRates") or {}
            listings.append({
                "id": str(obj["code"]),
                "url": f"https://realt.by/rent-flat-for-long/object/{obj['code']}/",
                "price_byn": to_number(rates.get(CURRENCY_BYN)),
                "price_usd": to_number(rates.get(CURRENCY_USD)),
                "address": realt_address(obj),
                "rooms": obj.get("rooms"),
                "area": obj.get("areaTotal"),
                "metro": obj.get("metroStationName"),
            })
        if not objects or len(listings) >= (props.get("totalCount") or 0):
            break
    return listings


SOURCES = {
    # key: (display name, fetch function(max_price, first_run))
    "kufar": ("Kufar", lambda max_price, first_run: fetch_kufar(max_price)),
    "realt": ("Realt.by", lambda max_price, first_run: fetch_realt(max_price, pages=5 if first_run else 1)),
}


# --------------------------------------------------------------------------- telegram

def telegram_call(token, method, payload=None):
    url = f"https://api.telegram.org/bot{token}/{method}"
    body = json.dumps(payload or {}).encode("utf-8")
    for _ in range(3):
        request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            details = error.read().decode("utf-8", "replace")
            if error.code == 429:  # rate limited: wait as Telegram asks
                retry_after = json.loads(details).get("parameters", {}).get("retry_after", 5)
                time.sleep(retry_after + 1)
                continue
            raise RuntimeError(f"Telegram {method} failed: HTTP {error.code} {details}") from None
    raise RuntimeError(f"Telegram {method} failed: rate limited too many times")


def make_notifier(token, chat_id):
    if not (token and chat_id):
        print("Telegram is not configured: printing messages here instead.\n")

        def notify(text):
            print(re.sub(r"</?b>", "", html.unescape(text)), end="\n\n")
        return notify

    def notify(text):
        telegram_call(token, "sendMessage", {"chat_id": chat_id, "text": text, "parse_mode": "HTML"})
        time.sleep(1)  # stay well under Telegram's per-chat limit
    return notify


def print_chat_ids(token):
    if not token:
        sys.exit("Set TELEGRAM_BOT_TOKEN first (in .env or the environment).")
    updates = telegram_call(token, "getUpdates").get("result", [])
    chats = {}
    for update in updates:
        message = update.get("message") or update.get("channel_post") or {}
        chat = message.get("chat")
        if chat:
            chats[chat["id"]] = chat.get("username") or chat.get("title") or chat.get("first_name") or ""
    if not chats:
        print("No messages found. Send any message to your bot in Telegram, then run this again.")
    for chat_id, name in chats.items():
        print(f"TELEGRAM_CHAT_ID={chat_id}    ({name})")


def format_number(value):
    return f"{round(value):,}".replace(",", " ")


def format_message(source_name, item):
    price = f"<b>{format_number(item['price_byn'])} BYN</b>"
    if item["price_usd"]:
        price += f" (~${format_number(item['price_usd'])})"
    lines = [f"🏠 {price} · {source_name}"]
    if item["address"]:
        lines.append(f"📍 {html.escape(str(item['address']))}")
    details = []
    if item["rooms"]:
        details.append(f"{item['rooms']}-комн.")
    if item["area"]:
        details.append(f"{format_number(to_number(item['area']))} м²")
    if item["metro"]:
        details.append(f"м. {html.escape(str(item['metro']))}")
    if details:
        lines.append(" · ".join(details))
    lines.append(item["url"])
    return "\n".join(lines)


# --------------------------------------------------------------------------- state

def load_state(path):
    if path.exists():
        state = json.loads(path.read_text(encoding="utf-8"))
    else:
        state = {}
    state.setdefault("seen", {})
    state.setdefault("failing", {})
    return state


def save_state(path, state):
    path.write_text(json.dumps(state, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def track_failure(state, key, name, error, notify):
    now = datetime.now(timezone.utc)
    info = state["failing"].get(key)
    if info is None:
        state["failing"][key] = {"since": now.isoformat(timespec="seconds"), "alerted": False}
    elif not info["alerted"] and now - datetime.fromisoformat(info["since"]) > ALERT_AFTER:
        minutes = int(ALERT_AFTER.total_seconds() // 60)
        notify(f"⚠️ {name}: не получается загрузить объявления больше {minutes} минут.\n"
               f"Ошибка: {html.escape(str(error))[:300]}")
        info["alerted"] = True


def track_recovery(state, key, name, notify):
    info = state["failing"].pop(key, None)
    if info and info["alerted"]:
        notify(f"✅ {name}: снова работает, слежу за объявлениями.")


# --------------------------------------------------------------------------- main

def check_all(state, max_price, notify):
    started = []  # sites checked for the first time (nothing sent for them yet)
    for key, (name, fetch) in SOURCES.items():
        first_run = key not in state["seen"]
        try:
            items = [i for i in fetch(max_price, first_run) if 0 < i["price_byn"] <= max_price]
        except Exception as error:  # network error, block, layout change...
            print(f"[{name}] failed: {error}", file=sys.stderr)
            track_failure(state, key, name, error, notify)
            continue
        track_recovery(state, key, name, notify)

        seen = state["seen"].setdefault(key, [])
        known = set(seen)
        new_items = [i for i in items if i["id"] not in known]
        if first_run:
            seen.extend(i["id"] for i in reversed(new_items))
            started.append(f"{name}: {len(items)}")
            print(f"[{name}] first run: remembered {len(items)} current listings, nothing sent")
        else:
            for item in reversed(new_items):  # oldest first, so the newest ends up at the bottom of the chat
                notify(format_message(name, item))
                seen.append(item["id"])
            print(f"[{name}] checked {len(items)} listings, new: {len(new_items)}")
        del seen[:-SEEN_LIMIT]

    if started:
        notify(f"👋 Слежу за арендой квартир в Минске до {max_price} BYN.\n"
               f"Сейчас подходящих объявлений: {', '.join(started)}.\n"
               f"Буду присылать только новые.")


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--get-chat-id", action="store_true",
                        help="show the chat id of whoever messaged the bot, then exit")
    parser.add_argument("--state", default=str(ROOT / "seen.json"),
                        help="file that remembers already sent listings (default: seen.json)")
    args = parser.parse_args()

    load_dotenv(ROOT / ".env")
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    max_price = int(os.environ.get("MAX_PRICE_BYN") or 1205)

    if args.get_chat_id:
        print_chat_ids(token)
        return
    if os.environ.get("GITHUB_ACTIONS") and not (token and chat_id):
        sys.exit("Add TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in Settings → Secrets and variables → Actions.")

    state_path = Path(args.state)
    state = load_state(state_path)
    before = json.dumps(state, sort_keys=True)
    try:
        check_all(state, max_price, make_notifier(token, chat_id))
    finally:  # keep progress even if Telegram failed midway, so nothing is sent twice
        if json.dumps(state, sort_keys=True) != before:
            save_state(state_path, state)


if __name__ == "__main__":
    main()
