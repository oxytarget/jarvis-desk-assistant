"""Клієнт HTTP-протоколу годинника SD PRO (Smart Weather Clock, ESP8266, екран 240x240).

Протокол — прості HTTP GET/POST без авторизації (див. PROTOCOL.md).
ESP8266 обробляє запити по одному, тому всі виклики серіалізуються замком.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request
import uuid

THEMES = {
    0: "Classic",
    1: "Weather",
    2: "Photo",
    3: "Dial",
    4: "Simple",
    5: "Weather forecast",
    6: "Flip Clock",
}
PHOTO_THEME = 2

# Ключі, які приймає /api/set (витягнуто з прошивки SDP_V1.1.8)
SAFE_KEYS = {
    "lcd_brightness", "nightbrightness", "nightmode", "starttime", "stoptime",
    "theme", "gifnum", "celsius", "mile", "time12_24", "timeformat", "timesync", "zone",
    "city", "color1", "color2", "color3", "ws_r", "ws_g", "ws_b", "ntp",
}
# ssid / password / weatherkey теж існують, але голосом їх не чіпаємо.


class DeviceError(Exception):
    pass


class Device:
    def __init__(self, host: str, timeout: float = 6.0):
        self.base = f"http://{host}"
        self.timeout = timeout
        self._lock = threading.Lock()

    # ---------------- низький рівень ----------------
    def _get(self, path: str, params: dict | None = None, raw: bool = False):
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        with self._lock:
            last = None
            for attempt in range(2):
                try:
                    with urllib.request.urlopen(url, timeout=self.timeout) as r:
                        data = r.read()
                    break
                except Exception as e:  # ESP іноді рве зʼєднання — одна повторна спроба
                    last = e
                    time.sleep(0.15)
            else:
                raise DeviceError(f"{path}: {last}")
        if raw:
            return data
        text = data.decode("utf-8", "replace")
        try:
            return json.loads(text)
        except ValueError:
            return text

    def _post_file(self, path: str, field: str, filename: str, content: bytes, ctype: str):
        boundary = "----kubik" + uuid.uuid4().hex
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
            f"Content-Type: {ctype}\r\n\r\n"
        ).encode() + content + f"\r\n--{boundary}--\r\n".encode()
        req = urllib.request.Request(
            self.base + path, data=body, method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        with self._lock:
            try:
                with urllib.request.urlopen(req, timeout=max(self.timeout, 30)) as r:
                    return r.status, r.read().decode("utf-8", "replace")
            except Exception as e:
                raise DeviceError(f"{path}: {e}")

    # ---------------- читання стану ----------------
    def config(self) -> dict:
        return self._get("/config")

    def version(self) -> str:
        return str(self._get("/version")).strip()

    def theme_list(self) -> dict:
        return self._get("/theme/list")

    def photo_list(self) -> dict:
        return self._get("/photo/list")

    # ---------------- керування ----------------
    def set(self, key: str, value) -> str:
        if key not in SAFE_KEYS:
            raise DeviceError(f"ключ {key!r} заборонений")
        return self._get("/api/set", {"key": key, "value": str(value)})

    def theme_toggle(self, theme_id: int, on: bool):
        return self._get("/theme/toggle", {"id": int(theme_id), "state": 1 if on else 0})

    def theme_interval(self, seconds: int):
        return self._get("/theme/interval", {"val": int(seconds)})

    def photo_toggle(self, name: str, on: bool):
        return self._get("/photo/toggle", {"name": name, "state": 1 if on else 0})

    def photo_interval(self, seconds: int):
        return self._get("/photo/interval", {"val": int(seconds)})

    def photo_upload(self, name: str, content: bytes):
        ctype = "image/gif" if name.lower().endswith(".gif") else "image/jpeg"
        return self._post_file("/photo/upload", "file", name, content, ctype)

    # /photo/delete навмисно не реалізовано: у прошивці SD PRO після видалення вмикаються всі фото,
    # а при розсинхронізованому списку вона може стерти ІНШИЙ файл (так зник IMG_4581.jpg). Лише перезапис.

    def restart(self):
        return self._get("/restart")

    # ---------------- зручні дії ----------------
    def only_theme(self, theme_id: int):
        """Залишити в циклі лише одну тему (спершу вмикаємо потрібну — прошивка
        не дозволяє вимкнути всі) і одразу перемкнути на неї."""
        state = self.theme_list()
        self.theme_toggle(theme_id, True)
        for t in state.get("themes", []):
            if t["id"] != theme_id and t.get("enabled"):
                self.theme_toggle(t["id"], False)
        try:
            self.set("theme", theme_id)
        except DeviceError:
            pass

    def brightness(self, value: int):
        value = max(2, min(99, int(value)))
        self.set("lcd_brightness", value)
        return value

    def clock_color(self, r: int, g: int, b: int):
        rgb565 = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
        self.set("color1", rgb565)
        self.set("ws_r", r)
        self.set("ws_g", g)
        self.set("ws_b", b)
        return rgb565
