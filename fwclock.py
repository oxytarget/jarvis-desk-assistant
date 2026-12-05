"""Годинник на прошивці Джарвіса (firmware/): обличчя малює сам годинник, ПК лише каже, що показати.

UDP (порт 4210): «F happy», «F talk sad», «M 57» (гучність голосу — рот у такт), «B 80», «N»/«W», «P».
HTTP: /info, POST /card (JPEG 240×240 — картка погоди / курсу), /reboot.
Налаштування, які раніше жили на годиннику (ключ OpenWeatherMap, місто, яскравість…), тепер у clock_settings.json.
"""
from __future__ import annotations

import io
import json
import os
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid

import cards
import timers
from assistant import Controller, DeviceError, SCREEN_UA, plural
from faces import FILE_NAMES

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS = os.path.join(HERE, "clock_settings.json")
FACES = set(FILE_NAMES) | {"night", "dance"}
NOT_HERE = "На прошивці Джарвіса цього немає — годинник тепер лише моє обличчя."


def is_jarvis(host: str) -> bool:
    try:
        with urllib.request.urlopen(f"http://{host}/info", timeout=3) as r:
            return json.loads(r.read()).get("version", "").startswith("JARVIS")
    except Exception:
        return False


def detect(host: str, wait: float = 20) -> str:
    """Яка прошивка на годиннику: "jarvis" / "stock". Під час входу в Windows Wi-Fi може ще не підключитись —
    чекаємо до wait с; не відповів — беремо те, що бачили минулого разу (після заливки — «jarvis»)."""
    deadline = time.time() + wait
    while True:
        if is_jarvis(host):
            kind = "jarvis"
            break
        try:
            with urllib.request.urlopen(f"http://{host}/version", timeout=3) as r:
                if r.status == 200:
                    kind = "stock"
                    break
        except Exception:
            pass
        if time.time() >= deadline:
            try:
                return json.load(open(SETTINGS, encoding="utf-8")).get("firmware", "jarvis")
            except (OSError, ValueError):
                return "stock"
        time.sleep(2)
    try:                                        # запамʼятати на наступний запуск
        st = json.load(open(SETTINGS, encoding="utf-8")) if os.path.exists(SETTINGS) else {}
        if st.get("firmware") != kind:
            st["firmware"] = kind
            with open(SETTINGS, "w", encoding="utf-8") as f:
                json.dump(st, f, ensure_ascii=False, indent=1)
    except (OSError, ValueError):
        pass
    return kind


class FwClock:
    """Звʼязок із прошивкою: UDP-команди й HTTP."""

    def __init__(self, host: str, port: int = 4210):
        self.host, self.port = host, port
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def send(self, line: str):
        try:
            self.sock.sendto((line.strip() + "\n").encode("utf-8"), (self.host, self.port))
        except OSError:
            pass

    def _get(self, path: str, timeout: float = 5):
        try:
            with urllib.request.urlopen(f"http://{self.host}{path}", timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            raise DeviceError(f"годинник відповів {e.code}")
        except OSError as e:
            raise DeviceError(f"годинник не відповідає ({e})")

    def info(self) -> dict:
        return json.loads(self._get("/info"))

    def card(self, jpeg: bytes):
        boundary = uuid.uuid4().hex
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"card\"; filename=\"card.jpg\"\r\n"
                f"Content-Type: image/jpeg\r\n\r\n").encode() + jpeg + f"\r\n--{boundary}--\r\n".encode()
        req = urllib.request.Request(f"http://{self.host}/card", data=body, method="POST",
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                r.read()
        except OSError as e:
            raise DeviceError(f"годинник не прийняв картку ({e})")

    def reboot(self):
        req = urllib.request.Request(f"http://{self.host}/reboot", data=b"", method="POST")
        try:
            urllib.request.urlopen(req, timeout=5).read()
        except OSError:
            pass


def pc_mac() -> str:
    """MAC дротової мережевої карти — для Wake-on-LAN (по Wi-Fi ПК зі сну майже ніколи не прокидається)."""
    import re
    import subprocess
    ps = ("$a = Get-NetAdapter -Physical | Where-Object { $_.Status -eq 'Up' }; "
          "$e = $a | Where-Object { $_.MediaType -eq '802.3' } | Select-Object -First 1; "
          "if (-not $e) { $e = $a | Select-Object -First 1 }; if ($e) { $e.MacAddress }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, timeout=20, creationflags=0x08000000)
    except (OSError, subprocess.SubprocessError):
        return ""
    mac = r.stdout.decode("utf-8", "replace").strip().replace("-", ":").upper()
    return mac if re.fullmatch(r"([0-9A-F]{2}:){5}[0-9A-F]{2}", mac) else ""


def card_jpeg(w: dict) -> bytes:
    """Та сама картка, що й раніше (cards.py), — готовим кадром JPEG."""
    img = cards.render_card(w, 1.0, 0.0).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    return buf.getvalue()


class FwController(Controller):
    """Те саме, що Controller (погода, міста, таймери, картки), але для прошивки Джарвіса."""

    def __init__(self, host: str, hold_seconds: int = 0):
        # навмисно без super().__init__: там слайдшоу заводської прошивки й фоновий потік облич
        self.dev = FwClock(host)
        self.host = host
        self.hold_seconds = hold_seconds
        self.online = False
        self.last_ok = 0.0
        self.version = ""
        self.avatar_mode = True
        self.screen = "avatar"
        self.screen_until = float("inf")
        self.face_desired = "idle"
        self.last_weather: dict | None = None
        self.last_card: dict | None = None
        self.timers = timers.Timers(self.ring, self.quiet)
        self._card_lock = threading.Lock()
        self._card_pending: threading.Event | None = None
        self._card_jpeg: bytes | None = None
        self._city_cache: dict[str, dict | None] = {}
        self._wx_cache: dict[tuple, tuple[float, dict]] = {}
        self.log: list[str] = []
        self.debug = bool(os.environ.get("KUBIK_DEBUG"))
        self.on_alert = None                 # голосовий помічник підписується: дзвіночок і голос
        self.settings = self._load()
        self.missing_faces = set()
        self.mac = self.settings.get("pc_mac", "")
        threading.Thread(target=self._detect_mac, daemon=True).start()

    def _detect_mac(self):
        mac = pc_mac()
        if mac:
            self.mac = mac
            if self.settings.get("pc_mac") != mac:
                self.settings["pc_mac"] = mac
                self._save()
            self.sync_wake()

    def sync_wake(self):
        """Годиннику: MAC цього ПК і коли найближчий будильник — щоб розбудити ПК, якщо той спатиме."""
        if self.mac:
            self.dev.send(f"K {self.mac}")
        items = list(self.timers.items)
        self.dev.send(f"A {int(items[0].due) if items else 0}")

    # ---------- налаштування на ПК ----------
    def _load(self) -> dict:
        try:
            return json.load(open(SETTINGS, encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self):
        tmp = SETTINGS + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.settings, f, ensure_ascii=False, indent=1)
        os.replace(tmp, SETTINGS)

    def config(self, fresh: bool = False) -> dict:
        return dict(self.settings)

    def safe_state(self) -> dict:
        st = {k: v for k, v in self.settings.items() if k not in ("weatherkey", "password", "ssid")}
        try:
            st.update({k: v for k, v in self.dev.info().items() if k in ("version", "face", "screen", "brightness")})
        except DeviceError:
            st["online"] = False
        return st

    # ---------- звʼязок ----------
    def ping(self) -> bool:
        try:
            self.version = self.dev.info().get("version", "")
            self._ok()
        except DeviceError:
            self.online = False
        return self.online

    def enter_avatar_mode(self) -> str:
        self.dev.send(f"B {int(self.settings.get('brightness', 80))}")
        self.dev.send(f"F {self.face_desired if self.face_desired in FACES else 'idle'}")
        self.avatar_mode = True
        self.screen = "avatar"
        self._note("годинник на прошивці Джарвіса на звʼязку")
        return "Я на місці."

    def restore_clock(self) -> str:
        return ("Заводську прошивку можна повернути командою: python flash_clock.py "
                "firmware/stock/SDP_V1.1.8_20260611_174037.bin")

    # ---------- обличчя ----------
    def set_face(self, state: str, talk_mood: str = ""):
        if state not in FACES:
            return f"Невідомий стан обличчя: {state}"
        self.face_desired = state
        self.dev.send(f"F {state} {talk_mood}".strip())
        if self.screen != "avatar" and state != "night":
            self.screen = "avatar"           # будь-яке обличчя прибирає картку (поява з крапки)
        return f"Обличчя: {state}"

    def level(self, v: float):
        self.dev.send(f"M {max(0, min(100, int(v * 100)))}")

    def ring(self, item):
        self._note(f"⏰ {item.text}")
        self.set_face("alarm")
        if self.on_alert:
            threading.Thread(target=self.on_alert, args=(item,), daemon=True).start()

    def quiet(self):
        if self.face_desired == "alarm":
            self.set_face("idle")

    def night(self):
        self.sync_wake()                      # ПК засинає — годинник знає, коли його розбудити
        if self.screen == "night":
            return
        self.dev.send("N")
        self.face_desired = "night"
        self.screen = "night"
        self._note("Джарвіс засинає (за хвилину згасне)")

    def wake(self):
        if self.screen != "night":
            return
        # ПК прокинувся (від кнопки на годиннику, будильника, клавіші) — екран вмикаємо: після «магічного пакета»
        # Windows сама лишає його темним, і здається, що ПК досі спить
        import power
        threading.Timer(1.5, power.wake_display).start()
        self.dev.send("W")
        for d in (3, 8, 15):                  # мережа після сну оживає не одразу — «я тут» ще кілька разів,
            threading.Timer(d, self.dev.send, ("P",)).start()   # щоб годинник перестав будити й телефон це побачив
        self.face_desired = "idle"
        self.screen = "avatar"
        self._note("Джарвіс прокинувся")

    # ---------- картки ----------
    def prepare_card(self, w: dict):
        """Малюємо картку на ПК у фоні, поки Джарвіс говорить; на годинник — коли настане час показати."""
        ready = threading.Event()
        self._card_pending = ready
        self.last_card = w

        def run():
            try:
                with self._card_lock:
                    self._card_jpeg = card_jpeg(w)
            except Exception as e:
                self._card_jpeg = None
                self._note(f"картка не вдалась: {e}")
            finally:
                ready.set()

        threading.Thread(target=run, daemon=True).start()

    def _show_card(self) -> str:
        if not self._card_pending:
            return "Спершу спитай мене про погоду чи курс."
        self._card_pending.wait(15)
        if not self._card_jpeg:
            return "Не вдалося показати картку."
        self.dev.card(self._card_jpeg)
        self.screen = "card"
        return "Показую."

    def show_screen(self, screen: str) -> str:
        if screen == "card":
            return self._show_card()
        if screen == "screen_off":            # «вимкни екран»: гасимо екран (годинник засне сам — від power.py)
            import power
            power.monitor_off()
            return "Екран згашено."
        if screen == "pc_sleep":              # «приспи компʼютер»: справжній сон; годинник знає, коли розбудити
            import pc
            self.sync_wake()
            pc.sleep_soon(1.0)
            return "Засинаю."
        if screen == "night":
            self.night()
            return "Добраніч."
        if screen == "avatar":
            self.set_face(self.face_desired if self.face_desired not in ("night", "alarm") else "idle")
            return "Я тут!"
        if screen in ("weather", "forecast", "clock", "dial", "simple", "flip_clock"):
            if screen in ("weather", "forecast"):     # стандартних екранів прошивки вже немає — наша картка
                try:
                    self.prepare_card(self.weather_data())
                    return self._show_card()
                except DeviceError as e:
                    return f"Не вдалося показати погоду: {e}."
            return NOT_HERE
        return f"Невідомий екран {SCREEN_UA.get(screen, screen)}."

    # ---------- налаштування ----------
    def set_brightness(self, level: int | None = None, delta: int | None = None) -> str:
        cur = int(self.settings.get("brightness", 80))
        new = cur + delta if delta is not None else level
        if new is None:
            return "Не вказано рівень яскравості."
        new = max(2, min(100, int(new)))
        self.settings["brightness"] = new
        self._save()
        self.dev.send(f"B {new}")
        return f"Яскравість {new} {plural(new, 'відсоток', 'відсотки', 'відсотків')}."

    def set_flag(self, key: str, on: bool) -> str:
        if key in ("celsius", "mile"):
            self.settings[key] = 1 if on else 0
            self._save()
            return "Готово."
        return NOT_HERE

    def set_date_format(self, fmt: str) -> str:
        return NOT_HERE

    def set_clock_color(self, color) -> str:
        return NOT_HERE

    def set_gif(self, n: int) -> str:
        return NOT_HERE

    def sync_time(self) -> str:
        return "Годинник сам бере точний час з інтернету."

    def restart_device(self) -> str:
        self.dev.reboot()
        self.online = False
        return "Перезавантажую годинник."

    def use_city(self, place_en: str):
        if place_en.lower() != str(self.settings.get("city", "")).lower():
            self.settings["city"] = place_en
            self._save()
            self._note(f"місто → {place_en}")
