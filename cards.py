"""Власна картка погоди для годинника — у тому ж білому мінімалізмі, що й обличчя.

Три анімації (GIF 30 к/с, як обличчя):
  fcin  — обличчя заплющує очі, стягується у світну крапку, крапка розквітає в картку;
  fc    — картка по колу: жива іконка (дощ іде, сонце крутиться, сніг падає);
  fcout — картка згортається назад у крапку, з неї розкриваються очі й усмішка.
Картка: місто, велика температура з іконкою, опис, прогноз на 4 дні.

Запуск для перевірки:  python cards.py  -> faces/_card_preview.png і faces/_card_*.gif
"""
from __future__ import annotations

import io
import math
from dataclasses import replace

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

import faces
from faces import FRAME_MS, GLOW_RADIUS, GLOW_STRENGTH, SIZE, SS, ease, frames_for, hold, tween

LOOP = 2.0                       # с, цикл живої іконки
ICON_X, ICON_Y, ICON_S = 62, 82, 0.95
TEMP_X, TEMP_Y = 172, 106
DAY_X = (42, 120, 198)

_F: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}


def _font(name: str, px: int):
    key = (name, px)
    if key not in _F:
        try:
            _F[key] = ImageFont.truetype(name, px * SS)
        except OSError:
            _F[key] = ImageFont.truetype("arial.ttf", px * SS)
    return _F[key]


def _s(v: float) -> int:
    return int(round(v * SS))


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


# ---------------------------------------------------------------------------
# Іконки (ті самі, що й на сторінці; коди OpenWeatherMap 01d…50n)
# ---------------------------------------------------------------------------
def _disc(d, x, y, r, v):
    d.ellipse([_s(x - r), _s(y - r), _s(x + r), _s(y + r)], fill=v)


def _line(d, x0, y0, x1, y1, w, v):
    d.line([_s(x0), _s(y0), _s(x1), _s(y1)], fill=v, width=_s(w))
    _disc(d, x0, y0, w / 2, v)
    _disc(d, x1, y1, w / 2, v)


def _sun(d, x, y, s, t, v):
    _disc(d, x, y, 13 * s, v)
    rot = t / LOOP * math.pi / 4          # за цикл — рівно на один промінь, тож без шва
    for i in range(8):
        a = rot + i * math.pi / 4
        _line(d, x + math.cos(a) * 20 * s, y + math.sin(a) * 20 * s,
              x + math.cos(a) * 27 * s, y + math.sin(a) * 27 * s, 3.5 * s, v)


def _moon(d, x, y, s, v):
    _disc(d, x, y, 16 * s, v)
    _disc(d, x + 9 * s, y - 6 * s, 14 * s, 0)


def _cloud_shape(d, x, y, s, v):
    d.rounded_rectangle([_s(x - 30 * s), _s(y - 2 * s), _s(x + 30 * s), _s(y + 20 * s)], radius=_s(11 * s), fill=v)
    _disc(d, x - 12 * s, y - 2 * s, 14 * s, v)
    _disc(d, x + 8 * s, y - 8 * s, 18 * s, v)


def _cloud(d, x, y, s, v):
    _cloud_shape(d, x + s, y + s, s * 1.16, 0)      # темний зазор — відділяє хмару від сонця
    _cloud_shape(d, x, y, s, v)


def icon(d, code: str, x: float, y: float, s: float, t: float, a: float = 1.0):
    v = int(255 * a)
    kind, night = code[:2], code.endswith("n")

    def star(cx, cy, k):
        _moon(d, cx, cy, k, v) if night else _sun(d, cx, cy, k, t, v)

    if kind == "01":
        return star(x, y, s)
    if kind == "02":
        star(x + 12 * s, y - 10 * s, 0.75 * s)
        return _cloud(d, x - 4 * s, y + 8 * s, 0.85 * s, v)
    if kind == "03":
        return _cloud(d, x, y + 4 * s, s, v)
    if kind == "04":
        _cloud(d, x + 14 * s, y - 8 * s, 0.7 * s, int(v * 0.55))
        return _cloud(d, x - 4 * s, y + 6 * s, 0.9 * s, v)
    if kind == "50":
        for i, (w, dy) in enumerate(((56, -12), (42, 0), (52, 12))):
            dx = math.sin(2 * math.pi * t / LOOP + i) * 4 * s
            d.rounded_rectangle([_s(x - w / 2 * s + dx), _s(y + (dy - 3) * s), _s(x + w / 2 * s + dx), _s(y + (dy + 3) * s)],
                                radius=_s(3 * s), fill=v)
        return
    _cloud(d, x, y - 8 * s, 0.95 * s, v)
    if kind in ("09", "10"):
        for i in range(3):
            p = (t / 1.0 + i / 3) % 1
            xx, yy = x + (i - 1) * 15 * s - p * 4 * s, y + (18 + p * 14) * s
            _line(d, xx, yy, xx - 3 * s, yy + 7 * s, 3 * s, int(v * math.sin(p * math.pi)))
    elif kind == "13":
        for i in range(3):
            p = (t / LOOP + i / 3) % 1
            xx = x + (i - 1) * 15 * s + math.sin(2 * math.pi * t / 1.0 + i) * 2 * s
            _disc(d, xx, y + (18 + p * 16) * s, 2.6 * s, int(v * math.sin(p * math.pi)))
    elif kind == "11":
        pts = [(3, 12), (-8, 29), (0, 29), (-6, 45), (11, 23), (3, 23), (9, 12)]
        d.polygon([(_s(x + dx * s), _s(y + dy * s)) for dx, dy in pts], fill=v)


# ---------------------------------------------------------------------------
# Картка
# ---------------------------------------------------------------------------
def _text(d, x, y, text, font, v, anchor="ms"):
    if v > 0:
        d.text((_s(x), _s(y)), text, font=font, fill=v, anchor=anchor)


def _spaced(d, x, y, text, font, v, spacing=1.6):
    """Текст із розрядкою, по центру x (для назви міста)."""
    widths = [font.getlength(ch) / SS for ch in text]
    total = sum(widths) + spacing * (len(text) - 1)
    cx = x - total / 2
    for ch, w in zip(text, widths):
        _text(d, cx, y, ch, font, v, anchor="ls")
        cx += w + spacing


def _fit(text: str, font, max_w: float) -> str:
    if font.getlength(text) / SS <= max_w:
        return text
    while text and font.getlength(text + "…") / SS > max_w:
        text = text[:-1]
    return text.rstrip(" ,") + "…"


BOLD = "segoeuib.ttf"


def _fit_font(text: str, name: str, px: int, max_w: float, min_px: int = 12):
    """Найбільший шрифт ≤ px, у якому текст влазить у max_w."""
    while px > min_px and _font(name, px).getlength(text) / SS > max_w:
        px -= 2
    return _font(name, px)


def draw_card(d, t_d, w: dict, q: float = 1.0, t: float = 0.0):
    """d — шар іконок (зі сяйвом), t_d — шар тексту (чіткий, без сяйва).
    q — прогрес «розквітання» 0..1 (0 — лише крапка в центрі), t — час живої іконки.
    Великий жирний білий текст: на маленькому екрані з низькою яскравістю тонкий сірий не видно."""
    q2 = ease(_clamp((q - 0.25) / 0.75))
    q3 = ease(_clamp((q - 0.5) / 0.5))
    if q < 1:                                        # світна крапка, з якої все виростає
        _disc(d, 120, 100, 8 * (1 - q) + 2, int(255 * (1 - q)))
    ix, iy = 120 + (ICON_X - 120) * q, 100 + (ICON_Y - 100) * q
    icon(d, w.get("icon", "01d"), ix, iy, ICON_S * (0.3 + 0.7 * q), t, a=q)

    temp = f"{w['temp']}°"
    _text(t_d, TEMP_X, TEMP_Y + 8 * (1 - q2), temp, _fit_font(temp, BOLD, 62, 112), int(255 * q2))
    city = w.get("city", "").upper()
    _text(t_d, 120, 26, city, _fit_font(city, BOLD, 19, 220), int(255 * q3))
    desc = w.get("desc", "")
    if abs(w.get("feels", w["temp"]) - w["temp"]) >= 2:
        desc += f", відчув. {w['feels']}°"
    f_desc = _fit_font(desc, BOLD, 17, 226, 13)
    _text(t_d, 120, 140, _fit(desc, f_desc, 226), f_desc, int(235 * q3))

    days = (w.get("days") or [])[:3]
    if days:
        d.line([_s(20), _s(152), _s(220), _s(152)], fill=int(70 * q3), width=_s(1.5))
        f = _font(BOLD, 17)
        for x, day in zip(DAY_X, days):
            _text(t_d, x, 174, day["day"], f, int(215 * q3))
            icon(d, day["icon"], x, 195, 0.46, 0.25, a=q3)
            hi, lo = f"{day['max']}°", f"{day['min']}°"
            gap = 6
            wh, wl = f.getlength(hi) / SS, f.getlength(lo) / SS
            x0 = x - (wh + gap + wl) / 2
            _text(t_d, x0, 233, hi, f, int(255 * q3), anchor="ls")
            _text(t_d, x0 + wh + gap, 233, lo, f, int(150 * q3), anchor="ls")


def _usd(v: float) -> str:
    import markets
    return markets.fmt_usd(v)


def _triangle(d, cx, cy, up: bool, v):
    s = 7
    pts = [(cx - s, cy + s * 0.6), (cx + s, cy + s * 0.6), (cx, cy - s * 0.8)] if up else \
          [(cx - s, cy - s * 0.6), (cx + s, cy - s * 0.6), (cx, cy + s * 0.8)]
    d.polygon([(_s(x), _s(y)) for x, y in pts], fill=v)


ICON_PX = 28
_ICONS: dict[str, object] = {}


def _coin_icon(key: str | None):
    """Значок монети для монохромного екрана: «LA»-картинка (яскравість + прозорість), SS-масштаб.
    Темні логотипи (ефір тощо) інвертуємо, щоб їх було видно на чорному; найяскравіше — до білого."""
    if not key:
        return None
    if key in _ICONS:
        return _ICONS[key]
    import markets
    path = markets.icon_file(key)
    out = None
    if path:
        try:
            im = Image.open(path).convert("RGBA").resize((_s(ICON_PX), _s(ICON_PX)), Image.LANCZOS)
            lum, alpha = im.convert("L"), im.getchannel("A")
            px = [l for l, a in zip(lum.getdata(), alpha.getdata()) if a > 128]
            if px and sum(px) / len(px) < 100:
                lum = lum.point(lambda v: 255 - v)
                px = [255 - v for v in px]
            top = max(px) if px else 255
            if top and top < 255:
                lum = lum.point(lambda v: min(255, int(v * 255 / top)))
            out = Image.merge("LA", (lum, alpha))
        except Exception:
            out = None
    _ICONS[key] = out
    return out


def draw_crypto(d, t_d, w: dict, q: float = 1.0, t: float = 0.0):
    """Курс криптовалюти: назва, велика ціна, ▲/▼ зміна за добу, графік за 7 днів (малюється зліва направо)."""
    q2 = ease(_clamp((q - 0.25) / 0.75))
    q3 = ease(_clamp((q - 0.5) / 0.5))
    if q < 1:
        _disc(d, 120, 100, 8 * (1 - q) + 2, int(255 * (1 - q)))
    title = (w.get("name") or w.get("symbol", "")).upper()
    ic = _coin_icon(w.get("icon"))
    if ic is not None and getattr(t_d, "_image", None) is not None:
        # значок монети ліворуч від назви; група «значок + назва» по центру
        f = _fit_font(title, BOLD, 19, 220 - ICON_PX - 7)
        tw = f.getlength(title) / SS
        x0 = 120 - (ICON_PX + 7 + tw) / 2
        mask = ic.getchannel("A").point(lambda a: int(a * q3))
        t_d._image.paste(ic.getchannel("L"), (_s(x0), _s(19 - ICON_PX / 2)), mask)
        _text(t_d, x0 + ICON_PX + 7, 26, title, f, int(255 * q3), anchor="ls")
    else:
        _text(t_d, 120, 26, title, _fit_font(title, BOLD, 19, 220), int(255 * q3))
    price = _usd(w["price"])
    _text(t_d, 120, 80 + 8 * (1 - q2), price, _fit_font(price, BOLD, 50, 226), int(255 * q2))
    ch = w.get("change", 0.0)
    txt = f"{'+' if ch >= 0 else '−'}{abs(ch):.2f}% за добу"
    f = _font(BOLD, 17)
    tw = f.getlength(txt) / SS
    x0 = 120 - (tw + 20) / 2
    _triangle(d, x0 + 7, 105, ch >= 0, int(255 * q3))
    _text(t_d, x0 + 20, 111, txt, f, int(235 * q3), anchor="ls")

    pts = w.get("spark") or []
    if len(pts) >= 2:
        lo, hi = min(pts), max(pts)
        span = (hi - lo) or 1
        X0, X1, Y0, Y1 = 18, 222, 130, 192
        xy = [(X0 + (X1 - X0) * i / (len(pts) - 1), Y1 - (Y1 - Y0) * (v - lo) / span) for i, v in enumerate(pts)]
        n = max(2, int(len(xy) * _clamp(q * 1.15)))
        shown = xy[:n]
        # тьмяна заливка під графіком (без сяйва) і яскрава лінія (зі сяйвом)
        t_d.polygon([(_s(x), _s(y)) for x, y in shown] + [(_s(shown[-1][0]), _s(Y1 + 2)), (_s(X0), _s(Y1 + 2))],
                    fill=int(38 * q3))
        d.line([(_s(x), _s(y)) for x, y in shown], fill=255, width=_s(3), joint="curve")
        lx, ly = shown[-1]
        pulse = 4 + 2.5 * math.sin(math.pi * t / LOOP * 2) ** 2 if q >= 1 else 4
        _disc(d, lx, ly, pulse, 255)
    if w.get("uah"):
        u = "≈ " + f"{w['uah']:,}".replace(",", " ") + " грн"
        _text(t_d, 120, 226, u, _fit_font(u, BOLD, 17, 220), int(215 * q3))


def draw_fx(d, t_d, w: dict, q: float = 1.0, t: float = 0.0):
    """Табло офіційних курсів НБУ: код валюти і великий курс у гривнях."""
    q3 = ease(_clamp((q - 0.5) / 0.5))
    if q < 1:
        _disc(d, 120, 100, 8 * (1 - q) + 2, int(255 * (1 - q)))
    _text(t_d, 120, 26, "КУРСИ НБУ", _font(BOLD, 19), int(255 * q3))
    if w.get("date"):
        _text(t_d, 120, 46, f"на {w['date']}", _font(BOLD, 13), int(150 * q3))
    rows = (w.get("rates") or [])[:3]
    for i, r in enumerate(rows):
        qr = ease(_clamp((q - 0.3 - i * 0.15) / 0.5))
        y = 92 + i * 52
        _text(t_d, 24, y, r["cc"], _font(BOLD, 22), int(200 * qr), anchor="ls")
        _text(t_d, 216, y + 2, f"{r['rate']:.2f}", _font(BOLD, 40), int(255 * qr), anchor="rs")
        if i < len(rows) - 1:
            t_d.line([_s(24), _s(y + 16), _s(216), _s(y + 16)], fill=int(55 * qr), width=_s(1.5))


def _finish(big: Image.Image) -> Image.Image:
    img = big.resize((SIZE, SIZE), Image.LANCZOS)
    glow = img.filter(ImageFilter.GaussianBlur(GLOW_RADIUS)).point(lambda v: int(v * GLOW_STRENGTH))
    return ImageChops.lighter(img, glow)


def render_card(w: dict, q: float = 1.0, t: float = 0.0) -> Image.Image:
    icons = Image.new("L", (SIZE * SS, SIZE * SS), 0)
    text = Image.new("L", (SIZE * SS, SIZE * SS), 0)
    draw = {"crypto": draw_crypto, "fx": draw_fx}.get(w.get("kind"), draw_card)
    draw(ImageDraw.Draw(icons), ImageDraw.Draw(text), w, q, t)
    return ImageChops.lighter(_finish(icons), text.resize((SIZE, SIZE), Image.LANCZOS))


# ---------------------------------------------------------------------------
# GIF-анімації
# ---------------------------------------------------------------------------
def encode(imgs: list[Image.Image]) -> bytes:
    """Кадри L → GIF 25 к/с на екрані; однакові кадри з невидимим пікселем-маркером (як у faces.build)."""
    out, prev, marker = [], None, 0
    for im in imgs:
        q = faces._quant(im)
        b = q.tobytes()
        if b == prev:
            marker ^= 1
        prev = b
        out.append(faces._to_p(q, marker))
    buf = io.BytesIO()
    out[0].save(buf, "GIF", save_all=True, append_images=out[1:], duration=faces.GIF_DELAY, loop=0,
                optimize=False, disposal=1, palette=bytes(faces._PALETTE))   # половина: прошивка грає вдвічі довше
    return buf.getvalue()


def _face_frames(seq) -> list[Image.Image]:
    cache = {}
    out = []
    for f in seq:
        if f not in cache:
            cache[f] = faces.render(f)
        out.append(cache[f])
    return out


def _collapse():
    o, shut, line, dot, pulse, gone = faces._collapse_keys()
    t = faces.OUT_T
    return tween(o, shut, t[0]) + tween(shut, line, t[1]) + tween(line, dot, t[2])


def _appear():
    o, shut, line, dot, pulse, gone = faces._collapse_keys()
    over = replace(o, lh=80, rh=80)
    t = faces.IN_T
    return tween(dot, line, t[3]) + tween(line, replace(over, mscale=0.3), t[4]) + tween(replace(over, mscale=0.3), o, t[5])


BLOOM_S, FOLD_S = 0.45, 0.32
FCIN_SECONDS = round((len(_collapse()) + frames_for(BLOOM_S)) * FRAME_MS / 1000, 2)
FCOUT_SECONDS = round((frames_for(FOLD_S) + len(_appear())) * FRAME_MS / 1000, 2)


def build(w: dict) -> dict[str, bytes]:
    """Три GIF для годинника: {"fcin", "fc", "fcout"}."""
    still = render_card(w, 1.0, 0.0)
    nb, nf = frames_for(BLOOM_S), frames_for(FOLD_S)
    bloom = [render_card(w, ease(i / nb), 0.0) for i in range(1, nb + 1)]
    fold = [render_card(w, ease(1 - i / nf), 0.0) for i in range(1, nf + 1)]
    n = frames_for(LOOP)
    loop = [render_card(w, 1.0, i * LOOP / n) for i in range(n)]
    o = faces._collapse_keys()[0]
    return {
        "fcin": encode(_face_frames(_collapse()) + bloom + [still] * frames_for(3.0)),
        "fc": encode(loop),
        "fcout": encode(fold + _face_frames(_appear()) + _face_frames(hold(o, 2.5))),
    }


if __name__ == "__main__":
    import os
    import time
    sample = {"city": "Львів", "temp": 4, "feels": 1, "desc": "хмарно", "icon": "10d",
              "days": [{"day": "НД", "max": 5, "min": -1, "icon": "04d"}, {"day": "ПН", "max": 2, "min": -2, "icon": "02d"},
                       {"day": "ВТ", "max": 0, "min": -1, "icon": "13d"}, {"day": "СР", "max": -3, "min": -9, "icon": "01d"}]}
    t0 = time.time()
    gifs = build(sample)
    print(f"build {time.time() - t0:.2f} с", {k: f"{len(v) / 1024:.1f} KB" for k, v in gifs.items()},
          "fcin", FCIN_SECONDS, "fcout", FCOUT_SECONDS)
    out = os.path.join(faces.OUT_DIR, "_card_preview.png")
    sheet = Image.new("L", (SIZE * 3 + 20, SIZE), 40)
    for i, (q, t) in enumerate(((0.35, 0), (0.7, 0), (1.0, 0.5))):
        sheet.paste(render_card(sample, q, t), (i * (SIZE + 10), 0))
    sheet.save(out)
    for k, v in gifs.items():
        open(os.path.join(faces.OUT_DIR, f"_card_{k}.gif"), "wb").write(v)
    print("ok", out)
