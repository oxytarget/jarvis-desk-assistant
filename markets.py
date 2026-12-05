"""Курси: криптовалюти (CoinGecko) і валюти (НБУ). Без ключів.

coin_data("біток") → ціна в $, зміна за добу, графік за 7 днів, ≈ ціна в гривнях.
nbu_rates()       → офіційні курси НБУ (долар, євро, злотий, фунт).
"""
from __future__ import annotations

import io
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request

UA = {"User-Agent": "kubik-clock/1.0", "Accept": "application/json"}

# назва голосом / тікер → (id CoinGecko, як казати українською, тікер на Binance)
COINS: list[tuple[str, str, str, str]] = [
    (r"біт(ок|ка|ку|коїн\w*|койн\w*|коін\w*)|\bbtc\b|\bбтс\b|bitcoin", "bitcoin", "Біткоїн", "BTC"),
    (r"\bефір\w*|етер\w*|ефіріум\w*|\beth\b|ethereum", "ethereum", "Ефір", "ETH"),
    (r"солан\w*|\bsol\b|solana", "solana", "Солана", "SOL"),
    (r"\bтон\w*|\bton\b|тонкоїн\w*|toncoin", "the-open-network", "Тон", "TON"),
    (r"\bдог[еі]\w*|доджкоїн\w*|\bdoge\b|dogecoin", "dogecoin", "Доджкоїн", "DOGE"),
    (r"тезер\w*|\busdt\b|юсдт", "tether", "Тезер", ""),
    (r"\bріпл\w*|\bxrp\b|ріпп?л", "ripple", "Ріпл", "XRP"),
    (r"\bbnb\b|\bбнб\b|бінанс коїн", "binancecoin", "BNB", "BNB"),
    (r"кардано|\bada\b", "cardano", "Кардано", "ADA"),
    (r"\bтрон\w*|\btrx\b", "tron", "Трон", "TRX"),
    (r"лайткоїн\w*|\bltc\b", "litecoin", "Лайткоїн", "LTC"),
]
BINANCE_HOSTS = ("https://api.binance.com", "https://data-api.binance.vision")

FIAT = {"USD": ("долар", "долара"), "EUR": ("євро", "євро"), "PLN": ("злотий", "злотого"), "GBP": ("фунт", "фунта")}
FIAT_RE = [(r"долар|бакс|\busd\b", "USD"), (r"євро|\beur\b", "EUR"), (r"злот|\bpln\b", "PLN"), (r"фунт|\bgbp\b", "GBP")]

_cache: dict[str, tuple[float, object]] = {}
_lock = threading.Lock()


class MarketError(Exception):
    pass


def _get(url: str, ttl: float):
    with _lock:
        hit = _cache.get(url)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=8) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise MarketError("забагато запитів до біржі, спробуй за хвилину" if e.code == 429 else f"помилка {e.code}")
    except OSError as e:
        raise MarketError(f"немає звʼязку ({e})")
    with _lock:
        _cache[url] = (time.time(), data)
    return data


# ---------------------------------------------------------------------------
# Крипта
# ---------------------------------------------------------------------------
def coin_in_text(t: str) -> tuple[str, str, str] | None:
    """Знайома монета у фразі → (id CoinGecko, як казати, тікер)."""
    for pat, cid, uk, sym in COINS:
        if re.search(pat, t):
            return cid, uk, sym
    return None


def search_coin(name: str) -> tuple[str, str, str] | None:
    """Будь-яка інша монета — пошук CoinGecko за назвою чи тікером (кеш на годину)."""
    res = _get("https://api.coingecko.com/api/v3/search?" + urllib.parse.urlencode({"query": name.strip()}), 3600)
    coins = res.get("coins") or []
    return (coins[0]["id"], coins[0]["name"], coins[0]["symbol"].upper()) if coins else None


def resolve_coin(name: str) -> tuple[str, str, str] | None:
    return coin_in_text(name.lower()) or search_coin(name)


def _usd_uah() -> float | None:
    try:
        return next(r["rate"] for r in nbu_rates(("USD",))["rates"])
    except (MarketError, StopIteration):
        return None


def _binance(symbol: str) -> dict:
    """Ціна і зміна за добу + графік за 7 днів (свічки по 4 год) з публічного API Binance."""
    last = None
    for host in BINANCE_HOSTS:
        try:
            t = _get(f"{host}/api/v3/ticker/24hr?symbol={symbol}USDT", 30)
            k = _get(f"{host}/api/v3/klines?symbol={symbol}USDT&interval=4h&limit=42", 300)
            return {"price": float(t["lastPrice"]), "change": float(t["priceChangePercent"]),
                    "spark": [float(x[4]) for x in k], "high": float(t["highPrice"]), "low": float(t["lowPrice"])}
        except (MarketError, KeyError, ValueError) as e:
            last = e
    raise MarketError(str(last))


def _coingecko(coin_id: str) -> dict:
    m = _get("https://api.coingecko.com/api/v3/coins/markets?" + urllib.parse.urlencode(
        {"vs_currency": "usd", "ids": coin_id, "sparkline": "true", "price_change_percentage": "24h"}), 60)
    if not m:
        raise MarketError("не знайшов таку монету")
    c = m[0]
    spark = (c.get("sparkline_in_7d") or {}).get("price") or []
    step = max(1, len(spark) // 42)
    return {"price": float(c["current_price"]), "change": float(c.get("price_change_percentage_24h") or 0),
            "spark": spark[::step][-42:], "high": c.get("high_24h"), "low": c.get("low_24h"), "name": c["name"]}


# ---------------------------------------------------------------------------
# Значки монет: завантажуються один раз (CoinGecko, запасний — coincap) і лежать у icons/
# ---------------------------------------------------------------------------
ICON_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons")
_icon_failed: dict[str, float] = {}


def icon_key(coin_id: str) -> str:
    return re.sub(r"[^a-z0-9-]", "", (coin_id or "").lower())[:48]


def icon_file(key: str) -> str | None:
    key = icon_key(key)
    path = os.path.join(ICON_DIR, key + ".png")
    return path if key and os.path.exists(path) else None


def fetch_icon(coin_id: str, symbol: str = "") -> str | None:
    """Ключ значка (імʼя файла в icons/) або None. Картинку перезберігаємо через Pillow як PNG 128×128."""
    key = icon_key(coin_id)
    if not key:
        return None
    if icon_file(key):
        return key
    if time.time() - _icon_failed.get(key, 0) < 3600:
        return None
    urls = []
    try:
        m = _get("https://api.coingecko.com/api/v3/coins/markets?" + urllib.parse.urlencode(
            {"vs_currency": "usd", "ids": coin_id}), 3600)
        if m and str(m[0].get("image", "")).startswith("https://"):
            urls.append(m[0]["image"])
    except MarketError:
        pass
    sym = re.sub(r"[^a-z0-9]", "", (symbol or "").lower())
    if sym:
        urls.append(f"https://assets.coincap.io/assets/icons/{sym}@2x.png")
    from PIL import Image
    for u in urls:
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": UA["User-Agent"]}), timeout=6) as r:
                raw = r.read(800_000)
            im = Image.open(io.BytesIO(raw))
            im.load()
            im = im.convert("RGBA")
            im.thumbnail((128, 128), Image.LANCZOS)
            os.makedirs(ICON_DIR, exist_ok=True)
            im.save(os.path.join(ICON_DIR, key + ".png"), "PNG")
            return key
        except Exception:
            continue
    _icon_failed[key] = time.time()
    return None


def prefetch_icons():
    """Значки відомих монет — у фоні при старті, щоб перша картка була зі значком без затримки."""
    def run():
        for _pat, cid, _uk, sym in COINS:
            fetch_icon(cid, sym or ("USDT" if cid == "tether" else ""))
    threading.Thread(target=run, daemon=True).start()


def coin_data(coin_id: str, name_uk: str | None = None, symbol: str = "") -> dict:
    """Ціна в $, зміна за 24 год, графік за 7 днів і ≈ ціна в гривнях (за курсом НБУ).
    Спершу Binance (швидко, великі ліміти), інакше CoinGecko."""
    d = None
    if symbol:
        try:
            d = _binance(symbol)
        except MarketError:
            d = None
    if d is None:
        d = _coingecko(coin_id)
    rate = _usd_uah()
    try:
        icon = fetch_icon(coin_id, symbol or ("USDT" if coin_id == "tether" else ""))
    except Exception:
        icon = None
    return {"kind": "crypto", "id": coin_id, "symbol": symbol or coin_id[:5].upper(),
            "name": d.get("name") or name_uk or coin_id, "name_uk": name_uk or d.get("name") or coin_id,
            "price": d["price"], "change": round(d["change"], 2), "spark": [round(v, 10) for v in d["spark"]],
            "uah": round(d["price"] * rate) if rate else None, "high": d.get("high"), "low": d.get("low"),
            "icon": icon}


def fmt_usd(v: float) -> str:
    """Для екрана: $60 183 · $1 681.21 · $0.0821"""
    if v >= 1000:
        return "$" + f"{v:,.0f}".replace(",", " ")
    if v >= 1:
        return f"${v:,.2f}".replace(",", " ")
    return "$" + small(v)


def small(v: float) -> str:
    """0.05517 / 0.00000341 — без «e-06»: чотири значущі цифри після нулів."""
    if v <= 0:
        return "0"
    digits = max(4, 3 - int(f"{v:e}".split("e")[1]))
    return f"{v:.{digits}f}".rstrip("0").rstrip(".")


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def crypto_phrase(c: dict) -> str:
    p = c["price"]
    if p >= 100:
        n = round(p)
        price = f"{n} {_plural(n, 'долар', 'долари', 'доларів')}"
    elif p >= 1:
        price = f"{p:.2f}".replace(".", ",") + " долара"
    else:
        price = small(p).replace(".", ",") + " долара"
    ch = c["change"]
    trend = "за добу без змін" if abs(ch) < 0.05 else \
        f"{'плюс' if ch > 0 else 'мінус'} {abs(ch):.1f}".replace(".", ",") + " відсотка за добу"
    return f"{c['name_uk']} зараз {price}, {trend}."


# ---------------------------------------------------------------------------
# Валюти — НБУ
# ---------------------------------------------------------------------------
def nbu_rates(codes=("USD", "EUR", "PLN", "GBP")) -> dict:
    data = _get("https://bank.gov.ua/NBUStatService/v1/statdirectory/exchange?json", 1800)
    by = {x["cc"]: x for x in data}
    rates = [{"cc": cc, "rate": round(by[cc]["rate"], 2)} for cc in codes if cc in by]
    if not rates:
        raise MarketError("НБУ не відповів")
    return {"kind": "fx", "date": by[rates[0]["cc"]].get("exchangedate", ""), "rates": rates}


def fiat_in_text(t: str) -> str | None:
    for pat, cc in FIAT_RE:
        if re.search(pat, t):
            return cc
    return None


def fx_phrase(fx: dict, focus: str | None = None) -> str:
    def say(r):
        v = f"{r['rate']:.2f}".replace(".", ",")
        return f"{FIAT[r['cc']][0]} — {v} гривні"
    rates = fx["rates"]
    if focus:
        r = next((x for x in rates if x["cc"] == focus), None)
        if r:
            v = f"{r['rate']:.2f}".replace(".", ",")
            return f"Офіційний курс НБУ: {FIAT[focus][0]} коштує {v} гривні."
    return "Офіційні курси НБУ: " + ", ".join(say(r) for r in rates[:3]) + "."
