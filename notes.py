"""Памʼять Кубика: «запамʼятай, що код від домофону 1234», «що ти памʼятаєш?», «забудь усе».

Нотатки лежать у notes.json поруч (лише на цьому компʼютері). У режимі ШІ вони додаються до підказки моделі,
тож Кубик сам згадує їх у розмові («як звати мого кота?»).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import threading

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "notes.json")
MAX_NOTES = 100
_lock = threading.Lock()


def _load() -> list[dict]:
    try:
        with open(PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save(items: list[dict]):
    tmp = PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    os.replace(tmp, PATH)


def add(text: str) -> str:
    text = " ".join((text or "").split()).strip(" .")[:300]
    if not text:
        return "Що саме запамʼятати?"
    with _lock:
        items = _load()
        if any(n["text"].lower() == text.lower() for n in items):
            return "Це я вже памʼятаю."
        items.append({"text": text, "at": dt.datetime.now().strftime("%Y-%m-%d %H:%M")})
        _save(items[-MAX_NOTES:])
    return f"Запамʼятав: {text}."


def all_notes() -> list[dict]:
    with _lock:
        return _load()


def describe() -> str:
    items = all_notes()
    if not items:
        return "Поки що нічого не памʼятаю. Скажи «запамʼятай, що…»."
    last = [n["text"] for n in items[-6:]]
    more = f" І ще {len(items) - 6}." if len(items) > 6 else ""
    return "Я памʼятаю: " + "; ".join(last) + "." + more


def forget(what: str = "") -> str:
    """what порожнє — забути все; інакше — нотатки, де є ці слова."""
    with _lock:
        items = _load()
        if not what.strip():
            _save([])
            return f"Забув усе ({len(items)})." if items else "Я й так нічого не памʼятав."
        words = [w for w in what.lower().split() if len(w) > 2]
        keep = [n for n in items if not all(w[:5] in n["text"].lower() for w in words)]
        _save(keep)
        n = len(items) - len(keep)
        return f"Забув ({n})." if n else "Такого не памʼятаю."


def prompt_block() -> str:
    """Для системної підказки ШІ: що користувач просив запамʼятати."""
    items = all_notes()[-30:]
    if not items:
        return ""
    return "\n\nЩо користувач просив тебе запамʼятати (використовуй, коли доречно):\n" + "\n".join(
        f"- {n['text']} ({n['at']})" for n in items)
