"""Таймери, нагадування й будильник голосом.

«постав таймер на 5 хвилин», «нагадай через 10 хвилин подзвонити мамі», «нагадай о 18 30 купити хліб»,
«розбуди мене о 7 30», «будильник на 7», «скасуй таймер», «які таймери».
Коли час настає — Кубик на годиннику «дзвонить» (kb_alarm.gif), а сторінка подає сигнал і каже, про що нагадати.
Працює, поки запущено server.py і ПК не спить.
"""
from __future__ import annotations

import datetime as dt
import itertools
import re
import threading
import time
from dataclasses import dataclass, field

UNITS = [(r"секунд\w*|сек\b", 1), (r"хвилин\w*|хв\b", 60), (r"годин\w*|год\b", 3600)]


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def human(seconds: int) -> str:
    """5 хвилин / 1 годину 30 хвилин / 30 секунд (знахідний відмінок: «таймер на …»)."""
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    parts = []
    if h:
        parts.append(f"{h} {_plural(h, 'годину', 'години', 'годин')}")
    if m:
        parts.append(f"{m} {_plural(m, 'хвилину', 'хвилини', 'хвилин')}")
    if s and not h:
        parts.append(f"{s} {_plural(s, 'секунду', 'секунди', 'секунд')}")
    return " ".join(parts) or "0 секунд"


def parse_duration(t: str, num_words: dict[str, int]) -> tuple[int, int] | None:
    """Нормалізований текст → (секунди, позиція кінця фрази тривалості) або None.
    Розуміє: «5 хвилин», «пʼять хвилин», «годину», «півгодини», «півтори години», «1 годину 20 хвилин»."""
    total, end, acc, found = 0.0, 0, None, False
    for m in re.finditer(r"\S+", t):
        w = m.group()
        if re.fullmatch(r"\d+([.,]\d+)?", w):
            acc = (acc or 0) + float(w.replace(",", "."))
            continue
        if w in num_words:
            acc = (acc or 0) + num_words[w]
            continue
        if w in ("півтори", "півтора"):
            acc = 1.5
            continue
        if w in ("пів", "половину"):
            acc = 0.5
            continue
        if w.startswith("пів") and re.match(r"пів(годин|хвилин)", w):
            total += 1800 if "годин" in w else 30
            end, found, acc = m.end(), True, None
            continue
        unit = next((mult for pat, mult in UNITS if re.fullmatch(pat, w)), None)
        if unit:
            total += (acc if acc is not None else 1) * unit
            end, found, acc = m.end(), True, None
            continue
        if found and acc is None and w not in ("і", "та", "й"):
            break
        if not found:
            acc = None if w not in ("на", "через", "за") else acc
    return (int(total), end) if found and total > 0 else None


def parse_clock(t: str) -> tuple[int, int, int] | None:
    """«о 7 30», «на 7», «об 11 15 вечора» → (година, хвилина, кінець фрази)."""
    m = re.search(r"\b(?:о|об|на)\s+(\d{1,2})(?:\s+(\d{2}))?(\s+(?:ранку|вечора|дня|ночі))?", t)
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    part = (m.group(3) or "").strip()
    if part in ("вечора", "дня") and h < 12:
        h += 12
    if part == "ночі" and h == 12:
        h = 0
    if h > 23 or mi > 59:
        return None
    return h, mi, m.end()


@dataclass
class Item:
    id: int
    kind: str          # timer | reminder | alarm
    due: float
    text: str          # що сказати, коли спрацює
    label: str         # коротко для списку
    created: float = field(default_factory=time.time)


class Timers:
    def __init__(self, on_fire, on_quiet=None):
        self.on_fire = on_fire
        self.on_quiet = on_quiet
        self.items: list[Item] = []
        self.alerts: list[dict] = []
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        threading.Thread(target=self._loop, daemon=True, name="timers").start()

    def add(self, kind: str, due: float, text: str, label: str) -> Item:
        it = Item(next(self._ids), kind, due, text, label)
        with self._lock:
            self.items.append(it)
            self.items.sort(key=lambda x: x.due)
        return it

    def cancel(self, kind: str | None = None) -> int:
        with self._lock:
            keep = [i for i in self.items if kind and i.kind != kind]
            n = len(self.items) - len(keep)
            self.items = keep
        return n

    def ack(self) -> bool:
        with self._lock:
            had = bool(self.alerts)
            self.alerts = []
        if had and self.on_quiet:
            self.on_quiet()
        return had

    def view(self) -> dict:
        now = time.time()
        with self._lock:
            return {"timers": [{"id": i.id, "kind": i.kind, "label": i.label, "left": max(0, round(i.due - now))}
                               for i in self.items],
                    "alerts": [dict(a) for a in self.alerts]}

    def describe(self) -> str:
        v = self.view()["timers"]
        if not v:
            return "Зараз немає ні таймерів, ні нагадувань."
        parts = []
        for i in v[:3]:
            left = human(i["left"]).replace("годину", "година").replace("хвилину", "хвилина").replace("секунду", "секунда")
            parts.append(f"{i['label']} — лишилось {left}")
        return "; ".join(parts) + "."

    def _loop(self):
        while True:
            time.sleep(0.5)
            now = time.time()
            fired = []
            with self._lock:
                while self.items and self.items[0].due <= now:
                    fired.append(self.items.pop(0))
                # дзвінок, якого ніхто не вимкнув, сам стихає за хвилину
                expired = [a for a in self.alerts if now - a["at"] >= 60]
                self.alerts = [a for a in self.alerts if now - a["at"] < 60]
            if expired and not self.alerts and self.on_quiet:
                self.on_quiet()
            for it in fired:
                with self._lock:
                    self.alerts.append({"id": it.id, "kind": it.kind, "text": it.text, "at": now})
                try:
                    self.on_fire(it)
                except Exception as e:
                    print("таймер:", e, flush=True)


def at_clock(h: int, m: int) -> float:
    now = dt.datetime.now()
    t = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if t <= now:
        t += dt.timedelta(days=1)
    return t.timestamp()
