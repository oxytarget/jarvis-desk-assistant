"""Генератор облич аватара «Кубик» для екрана 240x240 (SD PRO / ESP8266).

Стиль: мінімалізм — білі очі-«таблетки» і тонкий рот на чорному, з легким сяйвом.
Запуск:  python faces.py   -> faces/kb_*.gif, faces/preview.png

Що виміряно на годиннику (див. PROTOCOL.md):
- поки грає GIF, HTTP обслуговується приблизно раз на 4 кадри, а довгий кадр блокує
  запити на весь свій час. Тому анімації йдуть 30 к/с (кадр 33 мс), а «паузи» складаються
  з багатьох коротких кадрів — так і плавно, і годинник відповідає за ~0.12 с;
- одна увімкнена GIF грає безперервно (слайдшоу її не перезапускає), тож довгий цикл
  спокою з кліпанням і поглядами працює.
Геометрія тут і в web/index.html однакова (координати 240x240).
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass, fields, replace

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

SIZE = 240
SS = 4                 # суперсемплінг для згладжування
GLOW_RADIUS = 4        # легке сяйво
GLOW_STRENGTH = 0.38
LEVELS = 48            # відтінків сірого в GIF
FRAME_MS = 40          # реальна тривалість кадру на годиннику: 25 к/с
DEVICE_SLOWDOWN = 2    # виміряно: прошивка SD PRO програє кожну затримку GIF удвічі довше
GIF_DELAY = FRAME_MS // DEVICE_SLOWDOWN   # тож у файл пишемо 20 мс — на екрані буде рівно 40 мс
OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "faces")

EYE_Y = 100
MOUTH_Y = 168


@dataclass(frozen=True)
class Face:
    lx: float = 80
    rx: float = 160
    ey: float = EYE_Y
    ew: float = 46
    lh: float = 72
    rh: float = 72
    dx: float = 0.0          # погляд
    dy: float = 0.0
    blink: float = 0.0       # 0 — відкриті, 1 — заплющені
    eyes: str = "open"       # open | happy | sleep
    mouth: str = "smile"     # smile | talk | ring | line | grin | slant | tiny
    mo: float = 0.0          # відкритість рота / пульс
    extra: str = ""          # dots | z
    t: float = 0.0           # час у циклі (для dots / z)
    mscale: float = 1.0      # розмір усмішки (для появи/зникнення)
    alpha: float = 1.0       # загальна яскравість кадру
    leye: str = ""           # інший вигляд лівого ока (підморгування)
    pulse: float = 1.0       # масштаб очей-сердечок
    fx: float = 0.0          # зсув усього обличчя (танець, трясіння)
    fy: float = 0.0


def _s(v: float) -> int:
    return int(round(v * SS))


def _cap(d, x, y, w):
    d.ellipse([_s(x - w / 2), _s(y - w / 2), _s(x + w / 2), _s(y + w / 2)], fill=255)


def _arc(d, cx, cy, rx, ry, a0, a1, width):
    """Дуга з круглими кінцями (кути як у PIL: 0° праворуч, за годинниковою, y донизу)."""
    d.arc([_s(cx - rx), _s(cy - ry), _s(cx + rx), _s(cy + ry)], start=a0, end=a1, fill=255, width=_s(width))
    for a in (a0, a1):
        r = math.radians(a)
        _cap(d, cx + (rx - width / 2) * math.cos(r), cy + (ry - width / 2) * math.sin(r), width)


def _heart(d, cx, cy, size, v=255):
    """Сердечко: два кола + трикутник."""
    s = size
    r = s * 0.29
    for sx in (-1, 1):
        d.ellipse([_s(cx + sx * s * 0.24 - r), _s(cy - s * 0.12 - r), _s(cx + sx * s * 0.24 + r), _s(cy - s * 0.12 + r)], fill=v)
    d.polygon([(_s(cx - s * 0.515), _s(cy - s * 0.04)), (_s(cx + s * 0.515), _s(cy - s * 0.04)), (_s(cx), _s(cy + s * 0.5))], fill=v)


def _shades(d, lx, rx, cy, t):
    """Темні окуляри: біла оправа, чорні скельця, відблиск пробігає скельцями."""
    for cx in (lx, rx):
        box = [_s(cx - 30), _s(cy - 18), _s(cx + 30), _s(cy + 20)]
        d.rounded_rectangle(box, radius=_s(12), fill=255)
        d.rounded_rectangle([_s(cx - 24), _s(cy - 12), _s(cx + 24), _s(cy + 14)], radius=_s(8), fill=0)
        # відблиск: діагональна смужка швидко пробігає скельцем раз на цикл (решту часу — спокій)
        p = (t / 2.0) % 1
        gx = cx - 40 + 300 * p
        if cx - 30 < gx < cx + 34:
            d.polygon([(_s(gx), _s(cy - 12)), (_s(gx + 8), _s(cy - 12)), (_s(gx - 6), _s(cy + 14)), (_s(gx - 14), _s(cy + 14))], fill=200)
            d.rounded_rectangle([_s(cx - 30), _s(cy - 18), _s(cx + 30), _s(cy + 20)], radius=_s(12), outline=255, width=_s(6))
    d.rounded_rectangle([_s(lx + 28), _s(cy - 10), _s(rx - 28), _s(cy - 4)], radius=_s(3), fill=255)   # перенісся


def _star(d, cx, cy, R, rot=0.0, v=255, k=0.45):
    pts = []
    for i in range(10):
        rr = R if i % 2 == 0 else R * k
        a = math.radians(-90 + rot + i * 36)
        pts.append((_s(cx + rr * math.cos(a)), _s(cy + rr * math.sin(a))))
    d.polygon(pts, fill=v)


def _eye(d, cx, cy, w, h, kind, blink, pulse=1.0, side=-1, t=0.0):
    """side: -1 ліве око, +1 праве (для «сумних» / «злих» повік, що нахилені до центру чи назовні)."""
    if kind == "happy":       # ∩
        _arc(d, cx, cy + 12, w / 2, 24, 200, 340, 9)
        return
    if kind == "heart":
        _heart(d, cx, cy + 2, 54 * pulse)
        return
    if kind == "sleep":       # ∪
        _arc(d, cx, cy - 6, w / 2 - 2, 16, 20, 160, 7)
        return
    if kind == "star":        # очі-зірки: захват
        _star(d, cx, cy, 31 * pulse)
        return
    if kind == "spiral":      # очі-спіралі: запаморочення, крутяться в різні боки
        pts = []
        for i in range(61):
            a = 2 * math.pi * 2.4 * i / 60 - side * 2 * math.pi * t / DIZZY_T
            rr = 2 + 22 * i / 60
            pts.append((_s(cx + rr * math.cos(a)), _s(cy + rr * math.sin(a))))
        d.line(pts, fill=255, width=_s(6), joint="curve")
        _cap(d, pts[-1][0] / SS, pts[-1][1] / SS, 6)
        return
    if w < 1:
        return
    h = max(h * (1 - 0.92 * blink), min(6, w))
    r = min(w, h) / 2
    d.rounded_rectangle([_s(cx - w / 2), _s(cy - h / 2), _s(cx + w / 2), _s(cy + h / 2)], radius=_s(r), fill=255)
    if kind in ("sad", "angry"):
        # «повіка» — чорний клин зверху: злі — брови донизу до центру (\ /), сумні — донизу назовні (/ \)
        top, drop = cy - h / 2 - 3, h * 0.46
        x_in, x_out = cx - side * (w / 2 + 3), cx + side * (w / 2 + 3)
        low = (x_in, top + drop) if kind == "angry" else (x_out, top + drop)
        d.polygon([(_s(x_out), _s(top)), (_s(x_in), _s(top)), (_s(low[0]), _s(low[1]))], fill=0)


def _mouth(d, f: Face):
    cx, cy = 120, MOUTH_Y
    m = f.mouth
    if m == "smile":
        if f.mscale >= 0.15:
            k = f.mscale
            _arc(d, cx, cy - 20 * k, 28 * k + 3.5 * (1 - k), 24 * k + 3.5 * (1 - k), 30, 150, 7)
    elif m == "talk":
        w, h = 34 + 8 * f.mo, 7 + 22 * f.mo
        d.rounded_rectangle([_s(cx - w / 2), _s(cy - h / 2), _s(cx + w / 2), _s(cy + h / 2)],
                            radius=_s(min(w, h) / 2), fill=255)
    elif m == "ring":
        r = 9 + 3 * f.mo
        d.ellipse([_s(cx - r), _s(cy - r), _s(cx + r), _s(cy + r)], outline=255, width=_s(5))
    elif m == "line":
        x = cx + 8
        d.rounded_rectangle([_s(x - 11), _s(cy - 3.5), _s(x + 11), _s(cy + 3.5)], radius=_s(3.5), fill=255)
    elif m == "tiny":
        w = 14 + 2 * f.mo
        d.rounded_rectangle([_s(cx - w / 2), _s(cy - 3), _s(cx + w / 2), _s(cy + 3)], radius=_s(3), fill=255)
    elif m == "grin":
        d.chord([_s(cx - 28), _s(cy - 32), _s(cx + 28), _s(cy + 16)], start=0, end=180, fill=255)
    elif m == "slant":
        t = f.mo
        y0, y1 = cy + 4 + 2 * t, cy - 4 - 2 * t
        d.line([_s(cx - 13), _s(y0), _s(cx + 13), _s(y1)], fill=255, width=_s(7))
        _cap(d, cx - 13, y0, 7)
        _cap(d, cx + 13, y1, 7)
    elif m == "smirk":                  # крива ухмилка вбік
        _arc(d, cx + 8, cy - 18, 24, 20, 20, 115, 7)
    elif m == "frown":                  # сумні губи ∩
        _arc(d, cx, cy + 16, 24, 18, 212, 328, 7)
    elif m == "laugh":                  # широко відкритий рот «ха-ха» (D) з язиком унизу
        ry, top = 24 + 10 * f.mo, cy - 16
        d.chord([_s(cx - 31), _s(top - ry), _s(cx + 31), _s(top + ry)], start=0, end=180, fill=255)
        d.ellipse([_s(cx - 14), _s(top + ry - 13), _s(cx + 14), _s(top + ry - 1)], fill=110)
    elif m == "wave":                   # хвиляста лінія — запаморочення
        pts = [(_s(cx - 26 + i * 52 / 24), _s(cy + 4.5 * math.sin(i / 24 * 2 * math.pi * 1.5 + 2 * math.pi * f.t / DIZZY_T)))
               for i in range(25)]
        d.line(pts, fill=255, width=_s(6), joint="curve")
        _cap(d, pts[0][0] / SS, pts[0][1] / SS, 6)
        _cap(d, pts[-1][0] / SS, pts[-1][1] / SS, 6)
    elif m == "grit":                   # зціплені зуби — злість
        d.rounded_rectangle([_s(cx - 25), _s(cy - 10), _s(cx + 25), _s(cy + 10)], radius=_s(9), outline=255, width=_s(5))
        d.line([_s(cx - 22), _s(cy), _s(cx + 22), _s(cy)], fill=255, width=_s(3))
        for x in (-9, 0, 9):
            d.line([_s(cx + x), _s(cy - 8), _s(cx + x), _s(cy + 8)], fill=255, width=_s(3))
    elif m == "ooh":                    # «О!» — здивування
        rx, ry = 11 + 1.5 * f.mo, 15 + 2.5 * f.mo
        d.ellipse([_s(cx - rx), _s(cy - ry), _s(cx + rx), _s(cy + ry)], outline=255, width=_s(6))


def _note(d, x, y, v, double=False):
    """Нотка ♪ (або ♫): головка, штиль, прапорець."""
    for k, ox in enumerate((0, 14) if double else (0,)):
        d.ellipse([_s(x + ox - 6), _s(y - 4.5), _s(x + ox + 5), _s(y + 4.5)], fill=v)
        d.line([_s(x + ox + 4), _s(y), _s(x + ox + 4), _s(y - 22)], fill=v, width=_s(3))
    if double:
        d.line([_s(x + 4), _s(y - 22), _s(x + 18), _s(y - 26)], fill=v, width=_s(4))
    else:
        d.line([_s(x + 4), _s(y - 22), _s(x + 11), _s(y - 14)], fill=v, width=_s(3))


_FONTS: dict[int, ImageFont.FreeTypeFont] = {}


def _font(px: int):
    if px not in _FONTS:
        try:
            _FONTS[px] = ImageFont.truetype("segoeuisl.ttf", _s(px))
        except OSError:
            _FONTS[px] = ImageFont.load_default()
    return _FONTS[px]


def _extra(d, f: Face):
    if f.extra == "dots":            # три крапки «думаю», хвиля з періодом 1.2 с
        for i in range(3):
            k = max(0.0, math.sin(2 * math.pi * (f.t / 1.2) - i * 0.9))
            r = 2.5 + 1.3 * k
            x, y = 176 + i * 13, 52 - 2 * k
            v = int(70 + 185 * k)
            d.ellipse([_s(x - r), _s(y - r), _s(x + r), _s(y + r)], fill=v)
    elif f.extra == "z":             # «z» спливають угору, період 2.4 с
        for i in range(3):
            p = (f.t / 2.4 + i / 3) % 1
            size = round(12 + 10 * p)
            d.text((_s(166 + 26 * p), _s(56 - 42 * p)), "z", font=_font(size), fill=int(235 * math.sin(p * math.pi)))
    elif f.extra == "notes":         # нотки пливуть угору з боків, період 1 с
        for i, (x, dbl) in enumerate(((22, False), (196, True))):
            p = (f.t / 1.0 + i * 0.5) % 1
            _note(d, x + 6 * math.sin(p * math.pi * 2), 200 - 150 * p, int(255 * math.sin(p * math.pi)), dbl)
    elif f.extra == "bang":          # «!!» з боків блимають — дзвонить
        if int(f.t * 8) % 2 == 0:
            for x in (22, 218):
                d.rounded_rectangle([_s(x - 4), _s(66), _s(x + 4), _s(112)], radius=_s(4), fill=255)
                d.ellipse([_s(x - 5), _s(120), _s(x + 5), _s(130)], fill=255)
    elif f.extra == "tear":          # сльоза котиться з лівого ока, період 1.6 с
        p = (f.t / 1.6) % 1
        x, y = f.lx - 16, EYE_Y + 30 + 62 * ease(p)
        v = int(255 * min(1.0, 4 * (1 - p)))
        d.ellipse([_s(x - 6), _s(y - 6), _s(x + 6), _s(y + 6)], fill=v)
        d.polygon([(_s(x - 5.5), _s(y - 2)), (_s(x + 5.5), _s(y - 2)), (_s(x), _s(y - 15))], fill=v)
    elif f.extra == "blush":         # румʼянець: тьмяні овали з рисками, ледь пульсують
        v = int(80 + 30 * (math.sin(2 * math.pi * f.t / 2.0) + 1) / 2)
        for cx in (f.lx - 8, f.rx + 8):
            d.ellipse([_s(cx - 17), _s(140 - 7), _s(cx + 17), _s(140 + 7)], fill=v)
            for k in (-8, 0, 8):
                d.line([_s(cx + k - 3), _s(144), _s(cx + k + 3), _s(136)], fill=min(255, v + 90), width=_s(2.5))
    elif f.extra == "vein":          # 💢 — знак злості пульсує над правим оком
        k = 1 + 0.18 * max(0.0, math.sin(2 * math.pi * f.t / 0.5))
        x0, y0 = 204, 42
        for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            ang = math.degrees(math.atan2(-sy, -sx))
            _arc(d, x0 + sx * 8 * k, y0 + sy * 8 * k, 7 * k, 7 * k, ang - 50, ang + 50, 4)
    elif f.extra == "sparkle":       # іскорки навколо — захват
        for i, (x, y) in enumerate(((30, 46), (212, 58), (208, 196), (34, 186))):
            k = max(0.0, math.sin(2 * math.pi * (f.t / 0.6 + (i % 2) / 2)))
            if k > 0.05:
                r = 3 + 8 * k
                d.polygon([(_s(x), _s(y - r)), (_s(x + r * 0.28), _s(y)), (_s(x), _s(y + r)), (_s(x - r * 0.28), _s(y))], fill=255)
                d.polygon([(_s(x - r), _s(y)), (_s(x), _s(y + r * 0.28)), (_s(x + r), _s(y)), (_s(x), _s(y - r * 0.28))], fill=255)
    elif f.extra == "orbit":         # зірочки кружляють навколо голови — запаморочення
        for i in range(3):
            a = 2 * math.pi * (f.t / (3 * DIZZY_T) + i / 3)
            x, y = 120 + 78 * math.cos(a), 34 + 12 * math.sin(a)
            _star(d, x, y, 7 + 2 * math.sin(a), v=int(150 + 105 * (math.sin(a) + 1) / 2))


def render(f: Face) -> Image.Image:
    """Кадр у градаціях сірого (L), 240x240, з легким сяйвом."""
    big = Image.new("L", (SIZE * SS, SIZE * SS), 0)
    d = ImageDraw.Draw(big)
    if f.eyes == "shades":
        _shades(d, f.lx + f.dx, f.rx + f.dx, f.ey + f.dy, f.t)
    else:
        _eye(d, f.lx + f.dx, f.ey + f.dy, f.ew, f.lh, f.leye or f.eyes, f.blink, f.pulse, -1, f.t)
        _eye(d, f.rx + f.dx, f.ey + f.dy, f.ew, f.rh, f.eyes, f.blink, f.pulse, 1, f.t)
    _mouth(d, f)
    if f.fx or f.fy:                 # зсунути все обличчя (танець, трясіння), а «додатки» лишити на місці
        moved = Image.new("L", big.size, 0)
        moved.paste(big, (_s(f.fx), _s(f.fy)))
        big = moved
        d = ImageDraw.Draw(big)
    _extra(d, f)
    img = big.resize((SIZE, SIZE), Image.LANCZOS)
    if f.alpha < 1:
        img = img.point(lambda v: int(v * max(0.0, f.alpha)))
    glow = img.filter(ImageFilter.GaussianBlur(GLOW_RADIUS)).point(lambda v: int(v * GLOW_STRENGTH))
    return ImageChops.lighter(img, glow)


# ---------------------------------------------------------------------------
# Таймлайни (усі кадри по FRAME_MS)
# ---------------------------------------------------------------------------
def frames_for(seconds: float) -> int:
    return max(1, round(seconds * 1000 / FRAME_MS))


def hold(f: Face, seconds: float) -> list[Face]:
    return [f] * frames_for(seconds)


def ease(x: float) -> float:
    return x * x * (3 - 2 * x)


def tween(a: Face, b: Face, seconds: float) -> list[Face]:
    n = frames_for(seconds)
    out = []
    for i in range(1, n + 1):
        k = ease(i / n)
        kw = {fl.name: getattr(a, fl.name) + (getattr(b, fl.name) - getattr(a, fl.name)) * k
              for fl in fields(Face) if isinstance(getattr(a, fl.name), float | int)
              and not isinstance(getattr(a, fl.name), bool)}
        out.append(replace(b, **kw))
    return out


BLINK = (0.45, 1.0, 1.0, 0.5, 0.15)   # 5 кадрів × 40 мс = 200 мс — швидке живе кліпання


def blink(f: Face) -> list[Face]:
    return [replace(f, blink=b) for b in BLINK]


def periodic(f: Face, seconds: float, fn) -> list[Face]:
    """Безшовний цикл: fn(face, t) для t у [0, seconds)."""
    n = frames_for(seconds)
    return [fn(f, i * seconds / n) for i in range(n)]


BASE = Face()


def state_idle():
    o = BASE
    left = replace(o, dx=-7)
    right_up = replace(o, dx=6, dy=-2)
    return (hold(o, 2.3) + blink(o) + hold(o, 1.4)
            + tween(o, left, 0.16) + hold(left, 0.9) + tween(left, o, 0.16)
            + hold(o, 1.0) + blink(o) + hold(o, 0.08) + blink(o)
            + hold(o, 1.3) + tween(o, right_up, 0.16) + hold(right_up, 0.7) + tween(right_up, o, 0.16)
            + hold(o, 0.6))


def state_listen():
    o = replace(BASE, ew=48, lh=78, rh=78, mouth="ring")
    seq = periodic(o, 3.0, lambda f, t: replace(f, mo=(math.sin(2 * math.pi * t / 1.0) + 1) / 2))
    i = frames_for(1.7)
    for k, b in enumerate(BLINK):
        seq[i + k] = replace(seq[i + k], blink=b)
    return seq


def state_think():
    o = replace(BASE, lx=88, rx=168, ey=EYE_Y - 8, lh=50, rh=50, mouth="line", extra="dots")
    return periodic(o, 1.2, lambda f, t: replace(f, t=t))


def _speech(t: float, period: float = 3.0) -> float:
    """Псевдомовлення: склади + паузи між словами, безшовно з періодом 3 с."""
    w = 2 * math.pi / period
    syll = abs(math.sin(w * 7 * t)) * 0.75 + 0.25 * (math.sin(w * 4 * t + 1.3) + 1) / 2
    gap = 1 - 0.9 * max(0.0, math.sin(w * 2 * t + 0.4)) ** 12      # дві короткі паузи за цикл
    return max(0.0, min(1.0, syll * gap))


def state_talk():
    o = replace(BASE, mouth="talk")
    seq = periodic(o, 3.0, lambda f, t: replace(f, mo=_speech(t)))
    i = frames_for(2.0)
    for k, b in enumerate(BLINK):
        seq[i + k] = replace(seq[i + k], blink=b)
    return seq


def state_happy():
    o = replace(BASE, eyes="happy", mouth="grin")
    return periodic(o, 1.6, lambda f, t: replace(f, dy=-1.5 + 1.5 * math.sin(2 * math.pi * t / 0.8)))


def state_confused():
    o = replace(BASE, lh=40, rh=76, mouth="slant")
    seq = periodic(o, 2.0, lambda f, t: replace(f, mo=(math.sin(2 * math.pi * t / 1.0) + 1) / 2))
    i = frames_for(1.2)
    for k, b in enumerate(BLINK):
        seq[i + k] = replace(seq[i + k], blink=b)
    return seq


def state_sleep():
    o = replace(BASE, eyes="sleep", mouth="tiny", extra="z")
    return periodic(o, 2.4, lambda f, t: replace(f, t=t, mo=(math.sin(2 * math.pi * t / 2.4) + 1) / 2))


def _collapse_keys():
    """Ключові кадри «обличчя → світна крапка → ніщо» (для переходу на інший екран)."""
    o = BASE
    shut = replace(o, blink=1.0, mscale=0.5)                                  # очі заплющуються
    line = replace(o, blink=1.0, lx=120, rx=120, ew=64, mscale=0.0)          # зливаються в одну лінію
    dot = replace(line, blink=0.0, ew=16, lh=16, rh=16)                      # стягуються в крапку
    pulse = replace(dot, ew=22, lh=22, rh=22)                                 # крапка «дихає»
    gone = replace(dot, ew=0.0, lh=0.0, rh=0.0, alpha=0.0)
    return o, shut, line, dot, pulse, gone


def state_out():
    o, shut, line, dot, pulse, gone = _collapse_keys()
    black = replace(gone)
    return (tween(o, shut, OUT_T[0]) + tween(shut, line, OUT_T[1]) + tween(line, dot, OUT_T[2])
            + tween(dot, pulse, OUT_T[3]) + tween(pulse, gone, OUT_T[4]) + hold(black, 2.5))


def state_in():
    o, shut, line, dot, pulse, gone = _collapse_keys()
    over = replace(o, lh=80, rh=80)                                           # легкий «відскок»
    return (hold(gone, IN_T[0]) + tween(gone, pulse, IN_T[1]) + tween(pulse, dot, IN_T[2]) + tween(dot, line, IN_T[3])
            + tween(line, replace(over, mscale=0.3), IN_T[4]) + tween(replace(over, mscale=0.3), o, IN_T[5])
            + hold(o, 2.0))


# тривалості кроків переходів (с) — підтягнуті, щоб рух був жвавим
OUT_T = (0.12, 0.22, 0.18, 0.08, 0.16)
IN_T = (0.04, 0.14, 0.08, 0.18, 0.2, 0.14)
# скільки триває сама анімація (далі в GIF — лише утримання кадру)
OUTRO_SECONDS = round(sum(frames_for(x) for x in OUT_T) * FRAME_MS / 1000, 2)
INTRO_SECONDS = round(sum(frames_for(x) for x in IN_T) * FRAME_MS / 1000, 2)


def state_wink():
    o = BASE
    wink = replace(o, leye="happy", mouth="grin")
    return hold(o, 0.7) + [replace(o, blink=0.5)] * 2 + hold(wink, 0.9) + [replace(o, blink=0.4)] * 2 + hold(o, 0.3)


def state_love():
    o = replace(BASE, eyes="heart", mouth="smile")
    # серце «б'ється»: два удари за цикл
    return periodic(o, 1.0, lambda f, t: replace(f, pulse=round(1 + 0.12 * max(0.0, math.sin(2 * math.pi * t * 2)) ** 2, 3)))


def state_cool():
    o = replace(BASE, eyes="shades", mouth="smirk", ey=EYE_Y - 2)
    return periodic(o, 2.0, lambda f, t: replace(f, t=t))


def state_alarm():
    o = replace(BASE, ew=54, lh=56, rh=56, mouth="talk", extra="bang")
    # трусяться лише «!!» і рот — тоді зона змін мала, а файл легкий
    return periodic(o, 1.0, lambda f, t: replace(f, t=t, mo=round(0.7 + 0.3 * math.sin(2 * math.pi * t * 4), 2)))


DIZZY_T = 0.48     # с — оберт спіралей, хвиля рота й третина оберту зірочок


def _with_blink(seq: list[Face], at: float) -> list[Face]:
    i = frames_for(at)
    for k, b in enumerate(BLINK):
        if i + k < len(seq):
            seq[i + k] = replace(seq[i + k], blink=b)
    return seq


def state_sad():
    o = replace(BASE, eyes="sad", mouth="frown", extra="tear", lh=66, rh=66, ey=EYE_Y + 4)
    return _with_blink(periodic(o, 1.6, lambda f, t: replace(f, t=round(t, 3))), 1.0)


def state_angry():
    o = replace(BASE, eyes="angry", mouth="grit", extra="vein", lh=62, rh=62, ey=EYE_Y + 2)
    # очі ледь тремтять від злості, 💢 пульсує
    return periodic(o, 0.5, lambda f, t: replace(f, t=round(t, 3), dx=round(1.2 * math.sin(2 * math.pi * t * 4), 1)))


def state_laugh():
    o = replace(BASE, eyes="happy", mouth="laugh")
    # «ха-ха-ха»: рот відкривається 2.5 раза на секунду, очі підскакують у такт
    return periodic(o, 0.4, lambda f, t: replace(
        f, mo=round(abs(math.sin(math.pi * t / 0.4)), 2), dy=round(-3 * abs(math.sin(math.pi * t / 0.4)), 1)))


def state_shy():
    o = replace(BASE, eyes="happy", mouth="tiny", extra="blush", dx=-5, dy=5)
    return periodic(o, 2.0, lambda f, t: replace(f, t=round(t, 3)))


def state_star():
    o = replace(BASE, eyes="star", mouth="grin", extra="sparkle")
    return periodic(o, 0.6, lambda f, t: replace(f, t=round(t, 3), pulse=round(1 + 0.08 * math.sin(2 * math.pi * t / 0.6), 3)))


def state_dizzy():
    o = replace(BASE, eyes="spiral", mouth="wave", extra="orbit")
    return periodic(o, DIZZY_T, lambda f, t: replace(f, t=round(t, 3)))


def state_sus():
    o = replace(BASE, lh=26, rh=60, mouth="line")       # ліве око примружене — «щось тут не так»
    left, right = replace(o, dx=-9), replace(o, dx=9)
    return (hold(o, 0.4) + tween(o, left, 0.14) + hold(left, 0.8) + tween(left, right, 0.2) + hold(right, 0.8)
            + tween(right, o, 0.14) + hold(o, 0.3))


def state_wow():
    o = replace(BASE, ew=50, lh=84, rh=84, mouth="ooh", ey=EYE_Y - 4)
    return _with_blink(periodic(o, 1.4, lambda f, t: replace(f, mo=round((math.sin(2 * math.pi * t / 0.7) + 1) / 2, 2))), 1.0)


STATES = {
    "idle": state_idle,
    "listen": state_listen,
    "think": state_think,
    "talk": state_talk,
    "happy": state_happy,
    "confused": state_confused,
    "sleep": state_sleep,
    "out": state_out,
    "in": state_in,
    "wink": state_wink,
    "love": state_love,
    "cool": state_cool,
    "alarm": state_alarm,
    "sad": state_sad,
    "angry": state_angry,
    "laugh": state_laugh,
    "shy": state_shy,
    "star": state_star,
    "dizzy": state_dizzy,
    "sus": state_sus,
    "wow": state_wow,
}
# якщо на годиннику забракне місця для нової емоції — показуємо найближчу з базових
FALLBACK = {"sad": "confused", "angry": "confused", "laugh": "happy", "shy": "love", "star": "happy",
            "dizzy": "confused", "sus": "confused", "wow": "alarm"}

FILE_NAMES = {k: f"kb_{k}.gif" for k in STATES}
FILE_NAMES["night"] = "kb_night.gif"     # будується окремо (build_night): змінні тривалості кадрів
FILE_NAMES["dance"] = "kb_dance.gif"     # окремо (build_dance): 15 к/с — рухається все обличчя
DANCE_BPM = 120

_PALETTE = [v for g in range(256) for v in (g, g, g)]


def _quant(img: Image.Image) -> Image.Image:
    step = 255 / (LEVELS - 1)
    return img.point(lambda v: int(round(round(v / step) * step)))


def _to_p(q: Image.Image, marker: int) -> Image.Image:
    p = Image.frombytes("P", q.size, q.tobytes())
    p.putpalette(_PALETTE)
    p.putpixel((0, 0), marker)
    return p


def build(out_dir: str = OUT_DIR) -> dict[str, str]:
    os.makedirs(out_dir, exist_ok=True)
    paths, previews = {}, []
    cache: dict[Face, Image.Image] = {}
    for name, fn in STATES.items():
        seq = fn()
        imgs, prev, marker = [], None, 0
        for f in seq:
            if f not in cache:
                cache[f] = _quant(render(f))
            q = cache[f]
            qb = q.tobytes()
            if qb == prev:
                # Невидимий піксель (0 або 1 з 255) у кутку перемикаємо лише для однакових кадрів:
                # інакше Pillow склеїть їх в один довгий кадр, а довгий кадр блокує HTTP на годиннику.
                marker ^= 1
            prev = qb
            imgs.append(_to_p(q, marker))
        path = os.path.join(out_dir, FILE_NAMES[name])
        # palette= — одна глобальна палітра, без локальної таблиці кольорів у кожному кадрі
        imgs[0].save(path, save_all=True, append_images=imgs[1:], duration=GIF_DELAY,
                     loop=0, optimize=False, disposal=1, palette=bytes(_PALETTE))
        paths[name] = path
        previews.append(cache[seq[min(len(seq) // 3, len(seq) - 1)]])
        print(f"{FILE_NAMES[name]:16s} {len(seq):3d} кадрів  цикл {len(seq) * FRAME_MS / 1000:4.1f} с  "
              f"{os.path.getsize(path) / 1024:5.1f} KB")
    sheet = Image.new("L", (SIZE * len(previews) + 10 * (len(previews) - 1), SIZE), 40)
    for i, im in enumerate(previews):
        sheet.paste(im, (i * (SIZE + 10), 0))
    sheet.save(os.path.join(out_dir, "preview.png"))
    for name, fn in (("night", build_night), ("dance", build_dance)):
        path = os.path.join(out_dir, FILE_NAMES[name])
        data = fn()
        with open(path, "wb") as f:
            f.write(data)
        paths[name] = path
        print(f"{FILE_NAMES[name]:16s} {'особливий таймлайн':>28s}  {len(data) / 1024:5.1f} KB")
    return paths


def build_dance() -> bytes:
    """Танець у такт 120 уд/хв: підстрибує на кожну долю, погойдується вліво-вправо за 2 долі.
    Рухається все обличчя (велика зона змін), тому 15 к/с — щоб годинник встигав."""
    beat = 60 / DANCE_BPM
    n = 25                                   # кадрів на 2 долі: 25 × 40 мс = 1 с = 2 долі по 120 уд/хв
    o = replace(BASE, eyes="happy", mouth="grin", extra="notes")
    imgs = []
    for i in range(n):
        tb = i / n * 2                       # у долях: 0..2
        p = tb % 1
        bounce = -10 * math.sin(math.pi * p) ** 2            # угору на кожну долю
        sway = 10 * math.sin(math.pi * tb)                    # вліво-вправо за дві долі
        squash = 1 - 0.18 * max(0.0, math.cos(math.pi * p)) ** 6   # на «удар» очі трохи сплющуються
        f = replace(o, fx=round(sway, 1), fy=round(bounce, 1), t=round(tb * beat, 3),
                    ew=round(46 / squash ** 0.5, 1))
        imgs.append(render(f))
    return encode_frames(imgs, [round(2 * beat * 1000 / n)] * n)


# ---------------------------------------------------------------------------
# «На добраніч»: позіхає, засинає, хвилину спить, гасне (годинник програє це сам — ПК уже спить)
# ---------------------------------------------------------------------------
NIGHT_FADE_AT = 60.0     # с — коли починає гаснути


def encode_frames(imgs: list[Image.Image], durs: list[int]) -> bytes:
    """Кадри L + тривалості (мс) → GIF. Однакові кадри — з невидимим маркером, щоб Pillow їх не склеїв."""
    import io
    out, prev, marker, cache = [], None, 0, {}
    for im in imgs:
        q = cache.get(id(im))
        if q is None:
            q = cache[id(im)] = _quant(im)
        b = q.tobytes()
        if b == prev:
            marker ^= 1
        prev = b
        out.append(_to_p(q, marker))
    buf = io.BytesIO()
    # прошивка програє затримки вдвічі довше — пишемо половину (кратно 10 мс, як вимагає GIF)
    durs = [max(10, int(round(d / DEVICE_SLOWDOWN / 10.0)) * 10) for d in durs]
    out[0].save(buf, "GIF", save_all=True, append_images=out[1:], duration=durs, loop=0,
                optimize=False, disposal=1, palette=bytes(_PALETTE))
    return buf.getvalue()


def build_night() -> bytes:
    cache: dict[Face, Image.Image] = {}

    def img(f: Face) -> Image.Image:
        if f not in cache:
            cache[f] = render(f)
        return cache[f]

    o = BASE
    drowsy = replace(o, blink=0.55)
    yawn0 = replace(o, blink=0.75, mouth="ring", mo=0.0)
    yawn = replace(yawn0, mo=1.8)
    shut = replace(o, blink=1.0, mouth="tiny")
    asleep = replace(o, eyes="sleep", mouth="tiny", extra="z")
    fall = (tween(o, drowsy, 0.7) + hold(drowsy, 0.4) + tween(yawn0, yawn, 0.5) + hold(yawn, 0.35)
            + tween(yawn, yawn0, 0.4) + tween(replace(drowsy, mouth="tiny"), shut, 0.6) + hold(shut, 0.25))
    frames = [(img(f), FRAME_MS) for f in fall]
    # сон: лише «z» спливають (мала зона змін — малий файл); 8 к/с досить для повільного руху
    t, step = 0.0, 0.12
    while t < NIGHT_FADE_AT - len(fall) * FRAME_MS / 1000:
        frames.append((img(replace(asleep, t=round(t % 2.4, 2))), 120))
        t += step
    # гасне за 2.5 с
    for i in range(1, 21):
        frames.append((img(replace(asleep, t=round(t % 2.4, 2), alpha=round(1 - i / 20, 2))), 125))
        t += step
    black = Image.new("L", (SIZE, SIZE), 0)
    # темрява: перші 10 хв кадри по 1 с (годинник швидко відповість, якщо ПК прокинеться), далі по 5 с — ~4 год
    frames += [(black, 1000)] * 600 + [(black, 5000)] * 2880
    return encode_frames([f for f, _ in frames], [d for _, d in frames])


if __name__ == "__main__":
    build()
