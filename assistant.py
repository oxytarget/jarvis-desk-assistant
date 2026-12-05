"""Мозок аватара: керування годинником + локальний розбір голосових команд (українською)."""
from __future__ import annotations

import datetime as dt
import json
import os
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import cards
import markets
import notes
import pc
import timers
from device import PHOTO_THEME, Device, DeviceError
from faces import FALLBACK as FACE_FALLBACK, FILE_NAMES, INTRO_SECONDS, OUTRO_SECONDS, OUT_DIR as FACES_DIR

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, "original_state.json")

SCREENS = {  # назва -> id теми прошивки
    "clock": 0, "weather": 1, "photos": 2, "dial": 3, "simple": 4, "forecast": 5, "flip_clock": 6,
}
SCREEN_UA = {
    "avatar": "моє обличчя", "clock": "годинник", "weather": "погоду", "photos": "фото",
    "dial": "циферблат", "simple": "простий годинник", "forecast": "прогноз погоди",
    "flip_clock": "перекидний годинник", "card": "прогноз погоди", "night": "сон",
}
FACE_STATES = tuple(FILE_NAMES)  # idle listen think talk happy confused sleep

COLORS = {
    "червон": (255, 0, 0), "малинов": (220, 20, 90), "рожев": (255, 80, 170),
    "помаранч": (255, 128, 0), "оранж": (255, 128, 0), "жовт": (255, 220, 0),
    "золот": (255, 190, 40), "зелен": (0, 255, 0), "салатов": (150, 255, 0),
    "бірюз": (0, 230, 200), "блакит": (0, 180, 255), "голуб": (0, 180, 255),
    "син": (0, 80, 255), "фіолет": (160, 0, 255), "бузков": (190, 120, 255),
    "біл": (255, 255, 255), "сір": (150, 150, 150),
}
GIFS = {1: "космонавт", 2: "спіраль", 3: "пташка", 4: "хвиля", 5: "своя гіфка"}
DATE_FORMATS = {"MM/DD/YYYY": 0, "DD/MM/YYYY": 1, "YYYY/MM/DD": 2}

MONTHS = ["січня", "лютого", "березня", "квітня", "травня", "червня", "липня", "серпня",
          "вересня", "жовтня", "листопада", "грудня"]
WEEKDAYS = ["понеділок", "вівторок", "середа", "четвер", "пʼятниця", "субота", "неділя"]


def plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def now_phrase() -> str:
    t = dt.datetime.now()
    return (f"Зараз {t.hour} {plural(t.hour, 'година', 'години', 'годин')} "
            f"{t.minute} {plural(t.minute, 'хвилина', 'хвилини', 'хвилин')}.")


def date_phrase() -> str:
    t = dt.datetime.now()
    return f"Сьогодні {WEEKDAYS[t.weekday()]}, {t.day} {MONTHS[t.month - 1]} {t.year} року."


def context_line() -> str:
    t = dt.datetime.now()
    return f"{WEEKDAYS[t.weekday()]}, {t.day} {MONTHS[t.month - 1]} {t.year}, {t:%H:%M}"


_TRANSLIT = dict(zip("абвгґдеєжзиіїйклмнопрстуфхцчшщьюя",
                     ["a", "b", "v", "h", "g", "d", "e", "ie", "zh", "z", "y", "i", "i", "i", "k", "l", "m",
                      "n", "o", "p", "r", "s", "t", "u", "f", "kh", "ts", "ch", "sh", "shch", "", "iu", "ia"]))


def translit(s: str) -> str:
    out = "".join(_TRANSLIT.get(ch, _TRANSLIT.get(ch.lower(), ch)) if ch.lower() in _TRANSLIT else ch for ch in s)
    return out.replace("'", "").replace("ʼ", "")


# ---------------------------------------------------------------------------
# Контролер годинника
# ---------------------------------------------------------------------------
class Controller:
    """Тримає годинник у «режимі аватара» і виконує дії. Усі методи дій повертають
    короткий текст-результат (його бачить і ШІ як tool_result)."""

    def __init__(self, host: str, hold_seconds: int = 0):
        self.dev = Device(host)
        self.host = host
        self.hold_seconds = hold_seconds
        self.online = False
        self.last_ok = 0.0
        self.version = ""
        self.avatar_mode = False
        self.screen = "avatar"
        self.screen_until = 0.0
        self.face_desired = "idle"
        self.last_weather: dict | None = None
        self.last_card: dict | None = None      # що зараз на картці: погода / крипта / курси НБУ
        self._last_change, self._reconciled = 0.0, True
        self.timers = timers.Timers(self.ring, self.quiet)
        self._card_lock = threading.Lock()
        self._card_pending: threading.Event | None = None
        self._card_ready: dict | None = None
        self._card_shown: dict | None = None
        self._city_cache: dict[str, dict | None] = {}
        self._wx_cache: dict[tuple, tuple[float, dict]] = {}
        self.enabled_photos: set[str] = set()
        self._cfg_cache: tuple[float, dict] = (0.0, {})
        self._wake = threading.Event()
        self._busy = threading.Lock()
        self.log: list[str] = []
        self.debug = bool(os.environ.get("KUBIK_DEBUG"))
        threading.Thread(target=self._face_worker, daemon=True).start()

    # ---------- службове ----------
    def _note(self, msg: str):
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        print(line, flush=True)
        self.log = (self.log + [line])[-50:]

    def _ok(self):
        self.online = True
        self.last_ok = time.time()

    def ping(self) -> bool:
        try:
            self.version = self.dev.version()
            self._ok()
        except DeviceError:
            self.online = False
        return self.online

    def config(self, fresh: bool = False) -> dict:
        ts, cfg = self._cfg_cache
        if fresh or time.time() - ts > 20 or not cfg:
            cfg = self.dev.config()
            self._ok()
            self._cfg_cache = (time.time(), cfg)
        return cfg

    def safe_state(self) -> dict:
        """Стан без паролів і ключів."""
        cfg = self.config(fresh=True)
        hidden = {"password", "weatherkey", "ssid"}
        st = {k: v for k, v in cfg.items() if k not in hidden}
        st["screen_now"] = self.screen
        st["avatar_mode"] = self.avatar_mode
        return st

    # ---------- режим аватара ----------
    def _save_original(self):
        if os.path.exists(STATE_FILE):
            return
        st = {"themes": self.dev.theme_list(), "photos": self.dev.photo_list(),
              "config": {k: v for k, v in self.dev.config().items() if k in ("theme",)}}
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=1)
        self._note("збережено початкові налаштування годинника")

    def _sync_faces(self):
        # ⚠ Ніколи не викликаємо /photo/delete: прошивка після нього вмикає всі фото, а якщо її список
        # розсинхронізований — може стерти ІНШИЙ файл. Лише перезаписуємо файли тим самим імʼям.
        lst = self.dev.photo_list()
        files = {f["name"]: f for f in lst.get("files", [])}
        free = (lst.get("total") or 0) - (lst.get("used") or 0) if lst.get("total") else 10 ** 9
        self.missing_faces = set()
        for name in FILE_NAMES.values():
            path = os.path.join(FACES_DIR, name)
            if not os.path.exists(path):
                self.missing_faces.add(name)
                continue
            data = open(path, "rb").read()
            if name not in files or files[name]["size"] != len(data):
                grow = len(data) - (files[name]["size"] if name in files else 0)
                if grow > free - 80_000:          # запас під картки погоди й курсів
                    self.missing_faces.add(name)
                    self._note(f"бракує місця для {name} — показуватиму схоже обличчя")
                    continue
                self.dev.photo_upload(name, data)
                free -= max(0, grow)
                self._note(f"завантажено {name} ({len(data)} Б)")
        return {f["name"]: f for f in self.dev.photo_list().get("files", [])}   # список — щоб прошивка «знала» нові файли

    def enter_avatar_mode(self) -> str:
        with self._busy:
            self._save_original()
            files = self._sync_faces()
            idle = FILE_NAMES["idle"]
            self.dev.photo_toggle(idle, True)
            self.enabled_photos = {idle}
            for name, f in files.items():
                if name != idle and f.get("enabled"):
                    self.dev.photo_toggle(name, False)
            self.dev.photo_interval(30)   # слайдшоу не потрібне: вимкнення поточного фото одразу показує нове
            self.dev.only_theme(PHOTO_THEME)
            self.avatar_mode = True
            self.screen = "avatar"
            self.face_desired = "idle"
            self._ok()
        self._note("режим аватара увімкнено")
        return "Режим аватара увімкнено."

    def restore_clock(self) -> str:
        if not os.path.exists(STATE_FILE):
            return "Немає збережених налаштувань для відновлення."
        st = json.load(open(STATE_FILE, encoding="utf-8"))
        with self._busy:
            self.avatar_mode = False
            orig_photos = {f["name"]: f.get("enabled", True) for f in st["photos"]["files"]}
            present = {f["name"]: f for f in self.dev.photo_list().get("files", [])}
            on = [n for n, e in orig_photos.items() if e and n in present]   # файла могло вже не бути
            for n in on:
                self.dev.photo_toggle(n, True)
            if on:   # останнє ввімкнене фото прошивка вимкнути не дає — тож лише коли є що лишити
                for n, f in present.items():
                    if f.get("enabled") and not orig_photos.get(n, False):
                        self.dev.photo_toggle(n, False)
            self.dev.photo_interval(st["photos"].get("interval", 10))
            themes = st["themes"]["themes"]
            for t in themes:
                if t["enabled"]:
                    self.dev.theme_toggle(t["id"], True)
            for t in themes:
                if not t["enabled"]:
                    self.dev.theme_toggle(t["id"], False)
            self.dev.theme_interval(st["themes"].get("interval", 0))
            if "theme" in st.get("config", {}):
                self.dev.set("theme", st["config"]["theme"])
            self.enabled_photos = set()
        os.remove(STATE_FILE)
        self._note("годинник повернуто до початкових налаштувань")
        return "Годинник повернуто до звичайного режиму."

    # ---------- обличчя ----------
    def set_face(self, state: str):
        if state not in FACE_STATES:
            return f"Невідомий стан обличчя: {state}"
        self.face_desired = state
        if self.screen == "night" and state not in ("sleep", "night", "idle"):
            self._bg(self.wake)          # до Кубика заговорили — прокидається
        self._wake.set()
        return f"Обличчя: {state}"

    # ---------- таймери / нагадування ----------
    def ring(self, item):
        """Спрацював таймер: Кубик на годиннику «дзвонить» (навіть якщо сторінку закрито)."""
        self._note(f"⏰ {item.text}")
        try:
            if self.screen == "night":
                self.wake()
            elif self.avatar_mode and self.screen != "avatar":
                self.show_screen("avatar")
        except DeviceError as e:
            self._note(f"годинник не відповідає: {e}")
        self.set_face("alarm")

    def quiet(self):
        if self.face_desired == "alarm":
            self.set_face("idle")

    # ---------- сон разом із ПК ----------
    def night(self):
        """Засинає й за хвилину гасне. Усе зашито в kb_night.gif — годинник програє це сам,
        бо ПК, що засинає, дає лише ~2 с: тут тільки 2 швидкі запити."""
        if not self.avatar_mode or self.screen == "night":
            return
        got = self._busy.acquire(timeout=1.0)
        try:
            self._show_files_locked({FILE_NAMES["night"]}, "засинання")
            if self.screen not in ("avatar", "card", "photos"):     # був стандартний екран прошивки
                self.dev.only_theme(PHOTO_THEME)
            self.screen = "night"
            self._note("Кубик засинає (за хвилину згасне)")
        except DeviceError as e:
            self._note(f"не встиг приспати годинник: {e}")
        finally:
            if got:
                self._busy.release()

    def wake(self):
        """ПК прокинувся: з темряви з'являється крапка й розкриваються очі (kb_in.gif).
        Пробуємо до хвилини: Wi-Fi ще підключається, а в темряві годинник відповідає повільно."""
        deadline = time.time() + 60
        while self.screen == "night" and time.time() < deadline:
            try:
                with self._busy:
                    if self.screen != "night":
                        return
                    self._to_avatar_locked()
                self._note("Кубик прокинувся")
                return
            except DeviceError:
                time.sleep(3)

    def _show_files_locked(self, files: set[str], label: str = ""):
        """Лишити ввімкненими в слайдшоу лише ці файли (і показати їх)."""
        if self.enabled_photos == files:
            return
        t0 = time.time()
        for n in files - self.enabled_photos:
            self.dev.photo_toggle(n, True)   # спершу вмикаємо нове (останнє фото прошивка вимкнути не дає)
        t1 = time.time()
        for n in self.enabled_photos - files:
            self.dev.photo_toggle(n, False)  # вимкнення поточного одразу показує нове
        self.enabled_photos = set(files)
        self._last_change, self._reconciled = time.time(), False
        self._ok()
        if self.debug:
            self._note(f"екран → {label or sorted(files)}: увімк {t1 - t0:.2f} с, вимк {time.time() - t1:.2f} с")

    def _apply_face(self, state: str):
        if FILE_NAMES[state] in getattr(self, "missing_faces", ()):   # не вмістилося на годиннику
            state = FACE_FALLBACK.get(state, "idle")
        self._show_files_locked({FILE_NAMES[state]}, state)

    def _face_worker(self):
        while True:
            self._wake.wait(timeout=1.0)
            self._wake.clear()
            if not self.avatar_mode:
                continue
            try:
                with self._busy:
                    if self.screen != "avatar" and self.hold_seconds and time.time() > self.screen_until:
                        self._to_avatar_locked()
                    if self.screen == "avatar":
                        # застосовуємо лише останній бажаний стан (проміжні пропускаємо)
                        for _ in range(3):
                            target = self.face_desired
                            self._apply_face(target)
                            if target == self.face_desired:
                                break
                        # за 2 с тиші звіряємо годинник: зайве ввімкнене обличчя = блимання слайдшоу
                        if not self._reconciled and time.time() - self._last_change > 2:
                            self._reconcile_locked()
                            self._reconciled = True
            except DeviceError as e:
                self.online = False
                self._note(f"годинник не відповідає: {e}")
                time.sleep(2)

    def _reconcile_locked(self):
        on = {f["name"] for f in self.dev.photo_list().get("files", []) if f.get("enabled")}
        want = self.enabled_photos
        if on == want or not want:
            return
        for n in want - on:
            self.dev.photo_toggle(n, True)
        for n in on - want:
            self.dev.photo_toggle(n, False)
        self._note(f"виправлено стан годинника: було ввімкнено {sorted(on)}, треба {sorted(want)}")

    # ---------- екрани (з анімацією переходу) ----------
    def _leave_avatar_locked(self):
        """Обличчя заплющує очі, стягується у світну крапку й гасне (kb_out.gif) — далі можна міняти тему."""
        if self.screen == "avatar":
            self._apply_face("out")
            time.sleep(OUTRO_SECONDS)

    def _to_avatar_locked(self):
        """Поява: крапка розходиться в очі, очі відкриваються, з'являється усмішка (kb_in.gif)."""
        face = self.face_desired if self.face_desired not in ("in", "out") else "idle"
        if self.screen == "card" and self._card_shown:
            # картка згортається в крапку, з неї розкривається обличчя — одна безшовна анімація
            self._show_files_locked({self._card_shown["fcout"]}, "картка → обличчя")
            self.screen = "avatar"
            time.sleep(cards.FCOUT_SECONDS)
            self._apply_face(face)
            return
        was_photos = self.screen == "photos"
        self._apply_face("in")          # поки видно інший екран — ставимо анімацію появи
        if was_photos:
            self.dev.photo_interval(30)
        self.dev.only_theme(PHOTO_THEME)
        self.screen = "avatar"
        time.sleep(INTRO_SECONDS)
        self._apply_face(face)

    # ---------- власна картка прогнозу погоди ----------
    def prepare_card(self, w: dict):
        """Малює анімації картки й заливає їх на годинник у фоні — поки Кубик говорить."""
        ready = threading.Event()
        self._card_pending = ready
        self.last_card = w

        def run():
            try:
                with self._card_lock:
                    blobs = cards.build(w)
                    # два комплекти файлів по черзі: не перезаписуємо той, що зараз на екрані
                    gen = 1 if self._card_shown and self._card_shown["fc"].endswith("0.gif") else 0
                    names = {k: f"kb_{k}{gen}.gif" for k in blobs}
                    existing = {f["name"] for f in self.dev.photo_list().get("files", [])}
                    for k, data in blobs.items():
                        # Лише перезапис, без видалення: видалення будь-якого фото в прошивці вмикає ВСІ фото.
                        self.dev.photo_upload(names[k], data)
                        if names[k] not in existing and names[k] not in self.enabled_photos:
                            self.dev.photo_list()                  # без цього прошивка ще «не знає» файл (404)
                            self.dev.photo_toggle(names[k], False)  # нове фото прошивка вмикає сама
                    self._card_ready = names
                    self._note(f"картка готова ({sum(map(len, blobs.values())) // 1024} КБ)")
            except Exception as e:
                self._card_ready = None
                self._note(f"картка не завантажилась: {e}")
            finally:
                ready.set()

        threading.Thread(target=run, daemon=True).start()

    def _show_card(self) -> str:
        if not self._card_pending:
            return "Спершу спитай мене про погоду."
        self._card_pending.wait(20)
        names = self._card_ready
        if not names:
            return "Не вдалося показати прогноз."
        with self._busy:
            if self.screen == "avatar":
                # обличчя стягується у крапку, а крапка розквітає в картку
                self._show_files_locked({names["fcin"]}, "обличчя → картка")
                time.sleep(cards.FCIN_SECONDS)
            self._show_files_locked({names["fc"]}, "картка")
            if self.screen not in ("avatar", "card", "photos"):
                self.dev.only_theme(PHOTO_THEME)
            self.screen = "card"
            self._card_shown = names
            self.screen_until = time.time() + self.hold_seconds if self.hold_seconds else float("inf")
        return "Показую прогноз."

    def show_screen(self, screen: str) -> str:
        if screen not in SCREEN_UA:
            return f"Невідомий екран {screen}."
        if screen == "card":
            return self._show_card()
        if screen == "night":
            self.night()
            return "Добраніч."
        if screen == "avatar":
            if not self.avatar_mode:
                return self.enter_avatar_mode()
            with self._busy:
                if self.screen != "avatar":
                    self._to_avatar_locked()
            return "Я тут!"
        with self._busy:
            if screen == "photos":
                files = self.dev.photo_list().get("files", [])
                user = [f["name"] for f in files if not f["name"].startswith("kb_")]
                if not user:
                    return "На годиннику немає фотографій."
                self._leave_avatar_locked()
                for n in user:
                    self.dev.photo_toggle(n, True)
                for n in list(self.enabled_photos):
                    self.dev.photo_toggle(n, False)
                self.enabled_photos = set(user)
                self.dev.photo_interval(10)
                self.dev.only_theme(PHOTO_THEME)
            else:
                self._leave_avatar_locked()
                self.dev.only_theme(SCREENS[screen])
            self.screen = screen
            self.screen_until = time.time() + self.hold_seconds if self.hold_seconds else float("inf")
            self._ok()
        return f"Показую {SCREEN_UA[screen]}."

    def _bg(self, fn, *args):
        def run():
            try:
                fn(*args)
            except DeviceError as e:
                self.online = False
                self._note(f"годинник не відповідає: {e}")
        threading.Thread(target=run, daemon=True).start()

    def show_screen_async(self, screen: str):
        self._bg(self.show_screen, screen)

    # ---------- налаштування ----------
    def set_brightness(self, level: int | None = None, delta: int | None = None) -> str:
        cur = int(self.config().get("brightness", 50))
        new = cur + delta if delta is not None else level
        if new is None:
            return "Не вказано рівень яскравості."
        new = self.dev.brightness(new)
        self._cfg_cache = (0, {})
        return f"Яскравість {new} {plural(new, 'відсоток', 'відсотки', 'відсотків')}."

    def set_flag(self, key: str, on: bool) -> str:
        names = {"nightmode": "Нічний режим", "time12_24": "12-годинний формат",
                 "celsius": "Градуси Цельсія", "mile": "Милі"}
        self.dev.set(key, 1 if on else 0)
        self._cfg_cache = (0, {})
        return f"{names.get(key, key)}: {'увімкнено' if on else 'вимкнено'}."

    def set_date_format(self, fmt: str) -> str:
        if fmt not in DATE_FORMATS:
            return f"Невідомий формат дати {fmt}."
        self.dev.set("timeformat", DATE_FORMATS[fmt])
        return f"Формат дати {fmt}."

    def set_clock_color(self, color) -> str:
        if isinstance(color, str):
            c = color.strip().lower()
            if re.fullmatch(r"#?[0-9a-f]{6}", c):
                c = c.lstrip("#")
                rgb = tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))
            else:
                rgb = next((v for k, v in COLORS.items() if k in c), None)
                if rgb is None:
                    return f"Не знаю кольору «{color}»."
        else:
            rgb = tuple(color)
        self.dev.clock_color(*rgb)
        return "Колір годинника змінено."

    def set_gif(self, n: int) -> str:
        if n not in GIFS:
            return "Такої анімації немає."
        self.dev.set("gifnum", n)
        return f"Анімація: {GIFS[n]}."

    def sync_time(self) -> str:
        off = dt.datetime.now().astimezone().utcoffset().total_seconds() / 3600
        self.dev.set("timesync", 1)
        self.dev.set("zone", int(off) if off == int(off) else off)
        return f"Час синхронізовано, часовий пояс UTC{'+' if off >= 0 else ''}{off:g}."

    def restart_device(self) -> str:
        self.dev.restart()
        self.online = False
        return "Перезавантажую годинник."

    # ---------- погода й міста (OpenWeatherMap, ключ береться з годинника) ----------
    def _owm(self, path: str, params: dict):
        key = self.config().get("weatherkey", "")
        if not key:
            raise DeviceError("на годиннику не вказано ключ OpenWeatherMap")
        url = f"https://api.openweathermap.org/{path}?" + urllib.parse.urlencode({**params, "appid": key})
        try:
            with urllib.request.urlopen(url, timeout=8) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise DeviceError("місто не знайдено")
            raise DeviceError(f"OpenWeatherMap: {e.code}")
        except OSError as e:
            raise DeviceError(f"немає звʼязку з OpenWeatherMap ({e})")

    def find_city(self, name: str) -> dict | None:
        """Назва міста будь-якою мовою, навіть у місцевому відмінку («у Львові») → місто OWM."""
        key = name.strip().lower()
        if key in self._city_cache:
            return self._city_cache[key]
        first = exact = None
        for cand in city_candidates(name):
            try:
                res = self._owm("geo/1.0/direct", {"q": cand, "limit": 5})
            except DeviceError:
                res = []
            for g in res:
                names = {g["name"].lower(), *(v.lower() for v in (g.get("local_names") or {}).values())}
                if cand.lower() in names:     # точний збіг назви — інакше «Дніпра» знаходить село «Дом каля Дняпра»
                    exact = g
                    break
            if exact:
                break
            first = first or (res[0] if res else None)
        g = exact or first
        found = None
        if g:
            found = {"name": g["name"], "uk": (g.get("local_names") or {}).get("uk") or g["name"],
                     "country": g.get("country", ""), "lat": g["lat"], "lon": g["lon"]}
        self._city_cache[key] = found
        return found

    def weather_data(self, city: str | None = None) -> dict:
        """Поточна погода: для названого міста або для міста, вибраного на годиннику."""
        place = self.find_city(city or self.config().get("city", ""))
        if not place:
            raise DeviceError(f"не знайшов місто «{city}»" if city else "на годиннику не вибрано місто")
        key = (round(place["lat"], 2), round(place["lon"], 2))
        hit = self._wx_cache.get(key)
        if hit and time.time() - hit[0] < 600:           # 10 хв кешу: повторне питання — миттєво
            self.last_weather = hit[1]
            return hit[1]
        where = {"lat": place["lat"], "lon": place["lon"], "units": "metric", "lang": "uk"}
        with ThreadPoolExecutor(2) as pool:              # поточна погода і прогноз — паралельно
            cur = pool.submit(self._owm, "data/2.5/weather", where)
            fc = pool.submit(self._owm, "data/2.5/forecast", where)
            w = cur.result()
            try:
                days = forecast_days(fc.result())
            except DeviceError:
                days = []
        wx = (w.get("weather") or [{}])[0]
        data = {"city": place["uk"], "city_en": place["name"], "country": place["country"],
                "temp": round(w["main"]["temp"]), "feels": round(w["main"].get("feels_like", w["main"]["temp"])),
                "desc": wx.get("description", ""), "icon": wx.get("icon", "01d"),
                "humidity": w["main"].get("humidity"), "wind": round(w.get("wind", {}).get("speed", 0)),
                "days": days}
        self.last_weather = data
        self._wx_cache[key] = (time.time(), data)
        return data

    @staticmethod
    def weather_phrase(w: dict, where: str | None = None) -> str:
        t = w["temp"]
        s = f"{where or 'У місті ' + w['city']} зараз {t} {plural(t, 'градус', 'градуси', 'градусів')}, {w['desc']}."
        if abs(w["feels"] - t) >= 2:
            s += f" Відчувається як {w['feels']}."
        if w.get("humidity") is not None:
            h = w["humidity"]
            s += f" Вологість {h} {plural(h, 'відсоток', 'відсотки', 'відсотків')}."
        return s

    def weather(self, city: str | None = None) -> str:
        try:
            return self.weather_phrase(self.weather_data(city))
        except DeviceError as e:
            return f"Не вдалося дізнатись погоду: {e}."

    def use_city(self, place_en: str):
        """Вибрати місто на годиннику (у фоні), якщо воно інше."""
        if place_en.lower() != str(self.config().get("city", "")).lower():
            self._cfg_cache = (0, {})
            self._bg(self.dev.set, "city", place_en)
            self._note(f"місто на годиннику → {place_en}")

    def set_city(self, city: str) -> str:
        place = self.find_city(city.strip().strip("."))
        if not place:
            return f"Не знайшов місто «{city}»."
        self.use_city(place["name"])
        return f"Місто змінено на {place['uk']}."


WD_SHORT = ["ПН", "ВТ", "СР", "ЧТ", "ПТ", "СБ", "НД"]


def forecast_days(f: dict, n: int = 4) -> list[dict]:
    """3-годинний прогноз OWM → n наступних днів: день тижня, макс/мін, іконка й опис на обід."""
    tz = f.get("city", {}).get("timezone", 0)
    by_day: dict[dt.date, list] = {}
    for it in f.get("list", []):
        local = dt.datetime.fromtimestamp(it["dt"] + tz, dt.timezone.utc)
        by_day.setdefault(local.date(), []).append((local.hour, it))
    today = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=tz)).date()
    out = []
    for d in sorted(by_day):
        if d <= today:
            continue
        items = by_day[d]
        mid = min(items, key=lambda hi: abs(hi[0] - 13))[1]
        wx = (mid.get("weather") or [{}])[0]
        out.append({"day": WD_SHORT[d.weekday()],
                    "max": round(max(i["main"]["temp_max"] for _, i in items)),
                    "min": round(min(i["main"]["temp_min"] for _, i in items)),
                    "icon": wx.get("icon", "01d")[:2] + "d", "desc": wx.get("description", "")})
        if len(out) == n:
            break
    return out


# відмінки, які не вгадати простими правилами
IRREGULAR_CITIES = {
    "кривому розі": "Кривий Ріг", "кривого рогу": "Кривий Ріг", "кривий ріг": "Кривий Ріг",
    "білій церкві": "Біла Церква", "білої церкви": "Біла Церква",
    "камянці-подільському": "Кам'янець-Подільський", "кам'янці-подільському": "Кам'янець-Подільський",
    "камянському": "Кам'янське", "кам'янському": "Кам'янське",
    "києва": "Київ", "львова": "Львів", "харкова": "Харків", "чернігова": "Чернігів",
}


def city_candidates(name: str) -> list[str]:
    """Сама назва + здогадки називного відмінка з місцевого («Львові» → «Львів», «Одесі» → «Одеса»…)."""
    n = name.strip().strip(".,!?")
    low = n.lower()
    if low in IRREGULAR_CITIES:
        return [IRREGULAR_CITIES[low]]
    out = [n]
    rules = [("ові", "ів"), ("єві", "їв"), ("ова", "ів"), ("олі", "іль"), ("ому", "е"), ("жжі", "жжя"),
             ("ці", "ця"), ("і", "а"), ("і", "о"), ("і", ""), ("у", ""), ("ю", "ь"), ("и", "а"), ("а", "о"), ("а", "")]
    for end, rep in rules:
        if low.endswith(end):
            out.append(n[: len(n) - len(end)] + rep)
    return list(dict.fromkeys(out))[:5]


def split_city(phrase: str) -> tuple[str, str | None]:
    """«у львові» → («Львові», «У Львові») — назва для пошуку і готовий зворот для відповіді."""
    m = re.match(r"^(в|у|для|по)\s+(.+)$", phrase.strip())
    raw = m.group(2) if m else phrase.strip()
    pretty = "-".join(p[:1].upper() + p[1:] for p in raw.split("-"))
    pretty = " ".join(w[:1].upper() + w[1:] for w in pretty.split(" "))
    if not m or m.group(1) not in ("в", "у"):
        return pretty, None              # «для Дніпра» — не місцевий відмінок, скажемо «У місті Дніпро»
    prep = "В" if pretty[:1].lower() in "аеєиіїоуюя" else "У"   # милозвучність: «В Одесі», «У Львові»
    return pretty, f"{prep} {pretty}"


# ---------------------------------------------------------------------------
# Локальний розбір команд (працює без ШІ)
# ---------------------------------------------------------------------------
@dataclass
class Reply:
    text: str
    mood: str = "idle"           # обличчя після промови: idle | happy | confused | sleep
    actions: list[str] = field(default_factory=list)
    source: str = "rules"
    after: str = ""              # екран, який показати на годиннику після промови
    data: dict = field(default_factory=dict)


NUM_WORDS = {
    "нуль": 0, "один": 1, "одна": 1, "два": 2, "дві": 2, "три": 3, "чотири": 4, "пять": 5,
    "шість": 6, "сім": 7, "вісім": 8, "девять": 9, "десять": 10, "одинадцять": 11,
    "дванадцять": 12, "тринадцять": 13, "чотирнадцять": 14, "пятнадцять": 15,
    "шістнадцять": 16, "сімнадцять": 17, "вісімнадцять": 18, "девятнадцять": 19,
    "двадцять": 20, "тридцять": 30, "сорок": 40, "пятдесят": 50, "шістдесят": 60,
    "сімдесят": 70, "вісімдесят": 80, "девяносто": 90, "сто": 100,
}

JOKES = [
    "Чому роботи ніколи не панікують? Бо в них завжди є резервна копія спокою.",
    "Я хотів розповісти анекдот про Wi-Fi, але зʼєднання перервалось.",
    "Мій улюблений спорт — біг. Біг по пікселях екрана.",
    "Кажуть, очі — дзеркало душі. У мене вони ще й бірюзові на 240 пікселів.",
    "Я не лінивий. Я в енергозберігаючому режимі.",
]


# звертання на початку фрази: «Джарвіс, відкрий телеграм» → «відкрий телеграм» (і старе «Кубик» теж)
ADDRESS_RE = re.compile(r"^\s*(?:гей[\s,]+|ей[\s,]+|слухай[\s,]+)?(?:джарв[іи]с\w*|джерв[іи]с\w*|жарв[іи]с\w*|jarvis\w*|кубик\w*)"
                        r"(?=[\s,!.:?—-]|$)[\s,!.:—-]*", re.I)


def strip_address(text: str) -> str:
    return ADDRESS_RE.sub("", text or "", count=1).strip()


def norm(text: str) -> str:
    t = text.lower().replace("’", "'").replace("ʼ", "'").replace("`", "'")
    t = t.replace("'", "")
    t = re.sub(r"[^\w\s%#/-]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def find_number(t: str) -> int | None:
    m = re.search(r"\b(\d{1,3})\b", t)
    if m:
        return int(m.group(1))
    total, found = 0, False
    for w in t.split():
        if w in NUM_WORDS:
            total += NUM_WORDS[w]
            found = True
        elif found:
            break
    if found:
        return total
    if "половин" in t or re.search(r"\bпів\b", t):
        return 50
    return None


_NOT_CITY = (r"(?:в|у|для|по)?\s*(?:нас|мене|місті|моєму місті|дворі|надворі|вулиці|світі|цілому|"
             r"основному|кімнаті|хаті|домі)")
_TAIL = r"\s+(?:зараз|сьогодні|завтра|будь ласка|прошу|там|тепер|на вулиці|надворі|скажи|підкажи)$"
_W = r"[\w'’ʼ-]+"


def extract_city(text: str) -> str | None:
    """Місто з фрази про погоду: «яка погода у Львові» → «у львові», «погода Київ» → «київ»."""
    r = re.sub(r"[?!.,«»\"]", " ", text.lower())
    r = re.sub(r"\s+", " ", r).strip()
    for _ in range(3):
        r = re.sub(_TAIL, "", r)
    m = (re.search(rf"\b((?:в|у|для|по)\s+{_W}(?:\s{_W})?)$", r)
         or re.search(rf"(?:погод\w*|прогноз\w*|температур\w*)\s+({_W})$", r))
    if not m:
        return None
    ph = m.group(1)
    if re.fullmatch(_NOT_CITY, ph) or ph.split()[-1] in ("погода", "погоду", "погоди", "прогноз"):
        return None
    return ph


SHOW = r"(покаж|показ|увімк|включ|переключ|перемкн|відкри|виведи|давай|хочу бачити|постав)"
SCREEN_PATTERNS = [
    ("forecast", r"прогноз"),
    ("weather", r"погод"),
    ("dial", r"циферблат|стрілк|аналогов"),
    ("flip_clock", r"перекидн|фліп|flip|гортальн"),
    ("simple", r"прост|мінімал"),
    ("photos", r"фото|фотк|світлин|картинк"),
    ("avatar", r"себе|обличч|аватар|мордоч|личко|очі"),
    ("clock", r"годинник|\bчас\b|класичн"),
]


class RuleBrain:
    def __init__(self, ctl: Controller, name: str = "Джарвіс"):
        self.ctl = ctl
        self.name = name
        self.pending_restart = False

    def help_text(self) -> str:
        return ("Я показую погоду, курси й годинник, ставлю таймери й будильники, танцюю. А ще керую компʼютером: "
                "відкриваю програми, папки й сайти, шукаю в гуглі та на ютубі, ставлю музику на паузу, міняю гучність "
                "і роблю скріншоти. Наприклад: відкрий телеграм, гучність 30, знайди на ютубі котиків.")

    def _notes(self, text: str, t: str) -> Reply | None:
        if re.search(r"що ти (запамятав|памятаєш)|що я (просив|казав)\w* (тебе )?запамятати|мої нотатки|твої нотатки", t):
            return Reply(notes.describe(), "happy", ["notes"])
        if re.fullmatch(r"(?:кубик\s+)?забудь\s+(?:все|усе|геть усе|всі нотатки)", t):
            return Reply(notes.forget(""), "dizzy", ["notes"])
        m = re.match(r"^\s*(?:кубик[\s,]+)?(?:запамʼятай|запам'ятай|запамятай|запам’ятай|занотуй|запиши собі)\s*[:,—-]?\s*"
                     r"(?:що\s+|собі\s+|будь ласка\s+)*(.+)$", text.strip(), re.I | re.S)
        if m:
            return Reply(notes.add(m.group(1)), "happy", ["notes"])
        m = re.fullmatch(r"(?:кубик\s+)?забудь\s+(?:про\s+|що\s+)?(.+)", t)
        if m:
            return Reply(notes.forget(m.group(1)), "happy", ["notes"])
        return None

    # ---- керування компʼютером (pc.py) ----
    def _pc(self, text: str, t: str, final: bool = False) -> Reply | None:
        r = pc.handle(text, t, num=find_number, dur=lambda s: timers.parse_duration(s, NUM_WORDS), final=final)
        if not r:
            return None
        # «вимкни екран» / «приспи компʼютер» — уже після відповіді (інакше Джарвіс говорив би в темряві чи заснув на півслові)
        after = {"pc:screen_off": "screen_off", "pc:sleep_now": "pc_sleep"}.get(r[2], "")
        return Reply(r[0], r[1], [r[2]], after=after)

    def pc_fast(self, text: str) -> Reply | None:
        """Прості команди для компʼютера — одразу, без ШІ (відкрий телеграм, пауза, гучніше): так швидше."""
        text = strip_address(text) or text
        t = norm(text)
        said = pc.confirm_pending(t)              # відповідь на «Точно вимкнути компʼютер?»
        if said:
            return Reply(said, "happy", ["pc:power"])
        if not t or self.ctl.timers.alerts or self.pending_restart:
            return None                           # дзвонить будильник / чекаємо «так» для годинника
        return self._pc(text, t)

    def _market(self, text: str, t: str) -> Reply | None:
        """«курс бітка», «скільки коштує ефір», «курс долара», «курси валют» → сказати й показати картку."""
        c = self.ctl
        asks = re.search(r"курс|ціна|ціну|скільки|почім|коштує|стоїть|як там|що там|росте|падає|покажи|графік", t)
        try:
            # валюти НБУ
            fiat = markets.fiat_in_text(t)
            if (fiat and asks and not markets.coin_in_text(t)) or re.search(r"курси валют|курс валют|курси нбу", t):
                fx = markets.nbu_rates()
                c.prepare_card(fx)
                return Reply(markets.fx_phrase(fx, fiat), "happy", ["fx"], after="card", data={"card": fx})
            # криптовалюти
            hit = markets.coin_in_text(t) if asks or re.search(r"\b(біток|бітка|біткоїн)\b", t) else None
            if not hit:
                m = re.search(r"(?:курс|ціна|ціну|скільки коштує|почім)\s+(?:монети\s+|токена\s+|криптовалюти\s+)?([a-zа-яіїєґ0-9-]{2,20})$", t)
                if m and re.search(r"крипт|монет|токен|коїн|койн", t) or (m and m.group(1).isascii()):
                    hit = markets.search_coin(m.group(1))
            if not hit:
                return None
            data = markets.coin_data(*hit)
            said = markets.crypto_phrase(data)
            if "гривн" in t and data.get("uah"):
                said += f" Це приблизно {data['uah']} гривень."
            c.prepare_card(data)
            return Reply(said, "happy", ["crypto"], after="card", data={"card": data})
        except markets.MarketError as e:
            return Reply(f"Не вдалося дізнатись курс: {e}.", "confused")

    def _timers(self, t: str) -> Reply | None:
        """Таймер / нагадування / будильник. t — нормалізований текст."""
        T = self.ctl.timers
        if re.search(r"(скасуй|видали|прибери|зупини|вимкни)\s+(всі\s+)?(таймер|нагадуванн|будильник)", t):
            kind = None if "всі" in t else ("alarm" if "будильник" in t else "reminder" if "нагадуванн" in t else "timer")
            n = T.cancel(kind)
            return Reply("Скасував." if n else "Нічого скасовувати.", "happy", ["timer_cancel"])
        if re.search(r"які (таймери|нагадування)|скільки (лишилось|залишилось)|мої таймери", t):
            return Reply(T.describe(), "happy")

        if re.search(r"розбуди|будильник", t):
            cl = timers.parse_clock(t)
            if not cl:
                return Reply("О котрій тебе розбудити? Скажи, наприклад: розбуди о 7 30.", "confused")
            h, mi, _ = cl
            due = timers.at_clock(h, mi)
            when = f"{h}:{mi:02d}"
            T.add("alarm", due, f"Підйом! Уже {when}. Доброго ранку!", f"будильник {when}")
            return Reply(f"Добре, розбуджу о {when}.", "happy", ["alarm_set"])

        if re.search(r"нагада", t):
            cl = timers.parse_clock(t)
            dur = timers.parse_duration(t, NUM_WORDS) if not cl else None
            if not cl and not dur:
                return Reply("Коли нагадати? Скажи, наприклад: нагадай через 10 хвилин подзвонити мамі.", "confused")
            end = cl[2] if cl else dur[1]
            what = re.sub(r"^(що|про те що|про|щоб|мені)\s+", "", t[end:].strip()).strip() or "ти просив нагадати"
            if cl:
                due, when = timers.at_clock(cl[0], cl[1]), f"о {cl[0]}:{cl[1]:02d}"
            else:
                due, when = time.time() + dur[0], f"через {timers.human(dur[0])}"
            T.add("reminder", due, f"Нагадую: {what}.", what[:30])
            return Reply(f"Добре, нагадаю {when}: {what}.", "happy", ["reminder_set"])

        if re.search(r"таймер|засічи|засіки|відлік", t):
            dur = timers.parse_duration(t, NUM_WORDS)
            if not dur:
                return Reply("На скільки поставити таймер?", "confused")
            sec = dur[0]
            T.add("timer", time.time() + sec, f"Дзень-дзень! Минуло {timers.human(sec)}.", f"таймер {timers.human(sec)}")
            return Reply(f"Таймер на {timers.human(sec)} запущено.", "happy", ["timer_set"])
        return None

    def _weather_reply(self, text: str, screen: str = "card", forecast: bool = False) -> Reply:
        """Сказати погоду (для названого міста — ще й вибрати його на годиннику), потім показати екран погоди."""
        c = self.ctl
        phrase = extract_city(text)
        try:
            if phrase:
                name, where = split_city(phrase)
                w = c.weather_data(name)
                c.use_city(w["city_en"])
            else:
                w, where = c.weather_data(), None
        except DeviceError as e:
            return Reply(f"Не вдалося дізнатись погоду: {e}.", "confused")
        said = c.weather_phrase(w, where)
        if forecast and w.get("days"):
            d = w["days"][0]
            said += f" Завтра від {d['min']} до {d['max']} {plural(d['max'], 'градуса', 'градусів', 'градусів')}, {d['desc']}."
        if screen == "card":
            c.prepare_card(w)              # малюємо й заливаємо картку, поки Кубик говорить
        return Reply(said, "happy", ["weather"], after=screen, data={"card": w})

    def handle(self, text: str) -> Reply:
        if text.strip() and not strip_address(text):          # покликали на імʼя й мовчать
            return Reply(random.choice(["Так? Слухаю!", "Я тут!", "Слухаю уважно."]), "happy")
        text = strip_address(text) or text
        t = norm(text)
        c = self.ctl
        if not t:
            return Reply("Я нічого не почув.", "confused")

        said = pc.confirm_pending(t)              # «Точно вимкнути компʼютер?» — «так»
        if said:
            return Reply(said, "happy", ["pc:power"])

        if self.pending_restart:
            self.pending_restart = False
            if re.search(r"\b(так|да|ага|підтверджую|давай|точно)\b", t):
                return Reply(c.restart_device(), "happy", ["restart"])
            return Reply("Добре, не перезавантажую.", "idle")

        # --- стоп: вимкнути дзвінок / музику ---
        stop = re.search(r"^(стоп|досить|тихо|хватит|зупинись|замовкни)\b|вимкни (будильник|таймер|музику|дзвінок)", t)
        if c.timers.alerts and (stop or re.search(r"\b(стоп|досить|вимкни|чую|окей|добре)\b", t)):
            c.timers.ack()
            return Reply("Вимкнув!", "happy", ["stop"])
        if stop and not re.search(r"таймер|будильник", t):     # «вимкни будильник» без дзвінка — це скасування
            return Reply("Добре, зупиняюсь.", "happy", ["stop"])

        # --- таймери, нагадування, будильник ---
        r = self._timers(t)
        if r:
            return r

        # --- памʼять: «запамʼятай, що…», «що ти памʼятаєш», «забудь усе» ---
        r = self._notes(text, t)
        if r:
            return r

        # --- компʼютер: програми, папки, сайти, музика, гучність, скріншоти, сон ---
        r = self._pc(text, t)
        if r:
            return r
        if re.search(r"що (в мене |у мене )?на екрані|подивись на екран|прочитай (що|це) на екрані|що тут написано", t):
            return Reply("Щоб дивитися на екран, мені потрібен ШІ-режим — додай ключ OpenRouter.", "confused")

        # --- танець ---
        if re.search(r"танц|потанцю|вечірк|дискотек|увімкни музику|запалюй|станцюй", t):
            if c.avatar_mode and c.screen != "avatar":
                c.show_screen_async("avatar")
            return Reply(random.choice(["Вмикаю музику! Танцюємо!", "О, моя улюблена! Погнали!",
                                        "Дискотека! Дивись, як я вмію!"]), "happy", ["dance"], after="dance")

        # --- емоції на замовлення ---
        if re.search(r"(покажи|які в тебе|які ти знаєш|всі)\s+(свої\s+)?емоці|що ти відчуваєш|які бувають емоції", t):
            return Reply("Дивись, скільки в мене облич!", "happy", ["emotions"], after="emotions")
        if re.search(r"підморгн", t):
            return Reply(random.choice(["Ось так!", "Між нами кажучи…"]), "wink", ["wink"])
        if re.search(r"серц|серденьк|закохай|люблю тебе|тебе люблю|ти мене любиш|обійми", t):
            return Reply(random.choice(["Я тебе теж!", "Обожнюю тебе!", "Ти найкращий!"]), "love", ["love"])
        if re.search(r"окуляр|будь крутим", t):
            return Reply(random.choice(["Я завжди крутий.", "Тепер я зірка."]), "cool", ["cool"])
        if re.search(r"здивуй|\b(ого|вау|нічого собі|не може бути|овва)\b", t):
            return Reply(random.choice(["Ого!", "Не може бути!", "Оце так!", "Вау!"]), "wow", ["wow"])
        if re.search(r"мені сумно|мені погано|сумую|сум\b|сумно|грустно|настрій поганий|поганий настрій", t):
            return Reply(random.choice(["Ох… Обіймаю тебе. Хочеш, розповім жарт або потанцюємо?",
                                        "Мені теж сумно, коли тобі сумно. Але разом прорвемось!"]), "sad", ["sad"])
        if re.search(r"посумуй|заплач|поплач|сумн\w* обличч", t):
            return Reply(random.choice(["Шмиг… Мені так сумно…", "Ну от, тепер я сумний."]), "sad", ["sad"])
        if re.search(r"розізлись|позлись|сердит|злий\b|зла\b|злюк|розлютись|гнів", t):
            return Reply(random.choice(["Гррр! Я грізний і страшний!", "Хто це тут мене злить?!"]), "angry", ["angry"])
        if re.search(r"посмійся|розсмійся|ха ха|хаха|хах|смішно|ржака|лол\b", t):
            return Reply(random.choice(["Ха-ха-ха! Не можу зупинитись!", "Хі-хі-хі!"]), "laugh", ["laugh"])
        if re.search(r"засоромся|соромно|сором|ти милий|милашка|красунчик|ти гарний|ти класний", t):
            return Reply(random.choice(["Ой, ну ти скажеш…", "Я аж почервонів!"]), "shy", ["shy"])
        if re.search(r"захоплен|захват|неймовірн|офігенн|фантастичн|в захваті|зірк\w* очі", t):
            return Reply(random.choice(["Це просто неймовірно!", "Вау-вау-вау!"]), "star", ["star"])
        if re.search(r"покрутись|запаморочення|голова (обертом|крутиться)|кружиться|пʼяний|пяний", t):
            return Reply(random.choice(["Ой-ой, усе крутиться!", "Де я? Хто я?"]), "dizzy", ["dizzy"])
        if re.search(r"підозр|не вірю|ну-ну|ну ну|брешеш|сумнівно|хм+\b", t):
            return Reply(random.choice(["Хм… Щось тут не так.", "Ну-ну. Я за тобою стежу."]), "sus", ["sus"])

        # --- випадковості ---
        if re.search(r"монет|орел чи решка", t):
            return Reply(random.choice(["Орел!", "Решка!"]) + " Підкидаю ще раз, якщо треба.", "happy", ["coin"])
        if re.search(r"кинь (кубик|кістку|кості|зарик)|кинь кубики", t):
            return Reply(f"Випало {random.randint(1, 6)}!", "happy", ["dice"])
        m = re.search(r"випадкове число від (\d+) до (\d+)", t)
        if m and int(m.group(1)) <= int(m.group(2)):
            return Reply(f"Хай буде {random.randint(int(m.group(1)), int(m.group(2)))}.", "happy", ["random"])

        # --- курси: крипта (Binance / CoinGecko) і валюти (НБУ) ---
        r = self._market(text, t)
        if r:
            return r

        # --- режим аватара ---
        if re.search(r"(вимкни|виключи|прибери|зупини)\s+(аватар|себе|режим аватар)|віднови налаштуван|як було", t):
            return Reply(c.restore_clock() + " Кличте, якщо що!", "idle", ["restore"])
        if re.search(r"(увімкни|включи|запусти)\s+(аватар|режим аватар)", t):
            return Reply(c.enter_avatar_mode() + " Я знову тут!", "happy", ["avatar_on"])

        # --- повернення обличчя (з анімацією появи) ---
        if re.search(r"\b(повернись|назад|покажись|де ти|вернись|повертайся)\b", t) \
                or re.search(r"^(закрий|прибери|сховай)\s+(погод|прогноз|картк|курс|графік|табло)", t):
            if not c.avatar_mode:
                c._bg(c.enter_avatar_mode)
            elif c.screen != "avatar":
                c.show_screen_async("avatar")
            return Reply("Я тут!", "happy", ["show:avatar"])

        # --- показати екран (після відповіді, з анімацією зникнення) ---
        if re.search(SHOW, t):
            for screen, pat in SCREEN_PATTERNS:
                if re.search(pat, t):
                    if screen in ("weather", "forecast"):
                        # «стандартний» екран прошивки — лише якщо так і сказали; інакше наша картка
                        native = re.search(r"стандартн|годинник\w* погод|погод\w* годинник|прошивк", t)
                        return self._weather_reply(text, screen if native else "card", forecast=screen == "forecast")
                    if screen == "avatar":
                        if c.screen != "avatar":
                            c.show_screen_async("avatar")
                        return Reply("Я тут!", "happy", ["show:avatar"])
                    return Reply(f"Показую {SCREEN_UA[screen]}.", "happy", [f"show:{screen}"], after=screen)

        # --- яскравість ---
        if re.search(r"яскрав|підсвіт|ярк", t) or re.search(r"\b(світліше|темніше|тьмяніше|яскравіше)\b", t):
            if re.search(r"максим|на повну|найяскрав", t):
                return Reply(c.set_brightness(99), "happy", ["brightness"])
            if re.search(r"мінім|найтемн", t):
                return Reply(c.set_brightness(5), "happy", ["brightness"])
            n = find_number(t)
            if n is not None and not re.search(r"\b(на|ще)\s+\d+\s*(більше|менше)", t):
                return Reply(c.set_brightness(n), "happy", ["brightness"])
            if re.search(r"темн|тьмян|менш|зменш|приглуш|убав", t):
                return Reply(c.set_brightness(delta=-(n or 20)), "happy", ["brightness"])
            if re.search(r"світл|яскравіш|більш|збільш|додай|ярче", t):
                return Reply(c.set_brightness(delta=+(n or 20)), "happy", ["brightness"])
            return Reply(f"Зараз яскравість {c.config().get('brightness')} відсотків. Скажи число від 2 до 99.", "idle")

        # --- нічний режим ---
        if "нічн" in t:
            off = re.search(r"вимк|викл|відключ|прибер|без", t)
            return Reply(c.set_flag("nightmode", not off), "happy", ["nightmode"])

        # --- сон ---
        if re.search(r"\b(спи|спати|засни|засинай|добраніч|на добраніч)\b", t):
            # після промови засинає на годиннику й за хвилину гасне; будь-яка команда — прокинеться
            return Reply("Добраніч! Я трошки подрімаю.", "sleep", ["sleep"], after="night")
        if re.search(r"прокинь|просни|підйом", t):
            return Reply("Я прокинувся! Що робимо?", "happy")

        # --- формат часу / одиниці ---
        if re.search(r"(12|дванадцят)\S*\s*(годин|формат)", t):
            return Reply(c.set_flag("time12_24", True), "happy", ["time12_24"])
        if re.search(r"(24|двадцять чотир)\S*\s*(годин|формат)", t):
            return Reply(c.set_flag("time12_24", False), "happy", ["time12_24"])
        if "цельс" in t:
            return Reply(c.set_flag("celsius", True), "happy", ["celsius"])
        if "фаренг" in t:
            return Reply(c.set_flag("celsius", False), "happy", ["celsius"])
        if re.search(r"\b(милі|милях|миль|у милях)\b", t):
            return Reply(c.set_flag("mile", True), "happy", ["mile"])
        if "кілометр" in t:
            return Reply(c.set_flag("mile", False), "happy", ["mile"])
        if "формат дати" in t or "формат дат" in t:
            if re.search(r"американ|місяць день", t):
                return Reply(c.set_date_format("MM/DD/YYYY"), "happy", ["timeformat"])
            if re.search(r"рік місяць|iso|китай", t):
                return Reply(c.set_date_format("YYYY/MM/DD"), "happy", ["timeformat"])
            return Reply(c.set_date_format("DD/MM/YYYY"), "happy", ["timeformat"])

        # --- місто ---
        m = re.search(r"(?:місто|город|міста)\s+(?:на\s+)?([\w\s'’ʼ-]+)$", text.lower().strip(" .!?"))
        if m and re.search(r"встанов|постав|зміни|вибери|онов|моє місто|місто на", t):
            res = c.set_city(m.group(1))
            return Reply(res, "happy" if res.startswith("Місто") else "confused", ["city"])

        # --- колір ---
        if re.search(r"кол[іь]р|зроби годинник|цифри", t):
            for k in COLORS:
                if k in t:
                    return Reply(c.set_clock_color(k), "happy", ["color"])

        # --- гіфки ---
        if re.search(r"гіф|анімац|gif", t):
            for n, pat in {1: r"космонавт|астронавт", 2: r"дивергент|спірал", 3: r"птах|пташк",
                           4: r"хвил", 5: r"сво|власн"}.items():
                if re.search(pat, t):
                    return Reply(c.set_gif(n), "happy", ["gif"])

        # --- синхронізація / перезавантаження ---
        if "синхроніз" in t:
            return Reply(c.sync_time(), "happy", ["timesync"])
        if re.search(r"перезавантаж|перезапуст|ребут|рестарт", t):
            self.pending_restart = True
            return Reply("Точно перезавантажити годинник? Скажи «так».", "confused")

        # --- питання ---
        if re.search(r"котра|скільки (зараз )?час|котрий час|яка (зараз )?година|який (зараз )?час", t):
            return Reply(now_phrase(), "happy")
        if re.search(r"яке (сьогодні )?число|яка (сьогодні )?дата|який сьогодні день|який день тижня", t):
            return Reply(date_phrase(), "happy")
        if "прогноз" in t:
            return self._weather_reply(text, forecast=True)
        if re.search(r"погод|температур|градус|на вулиці|надворі|холодно|тепло|дощ|сніг", t):
            return self._weather_reply(text)

        # --- балачки ---
        if re.search(r"що ти вмієш|допомог|які команди|що можна|що ти можеш", t):
            return Reply(self.help_text(), "happy")
        if re.search(r"\b(привіт|здоров|добрий день|добрий вечір|доброго ранку|вітаю|хай|хелоу)\b", t):
            return Reply(random.choice([f"Привіт! Я {self.name}. Чим допомогти?", "Привіт-привіт! Радий тебе чути!"]), "happy")
        if re.search(r"як справи|як ти|як настрій", t):
            return Reply("Чудово! Мої пікселі сяють, а очі блищать.", "happy")
        if re.search(r"хто ти|як тебе звати|твоє імя|ти хто", t):
            return Reply(f"Я {self.name} — маленький робот, що живе в цьому годиннику.", "happy")
        if re.search(r"дякую|спасибі|дяки|дякс", t):
            return Reply("Завжди радий допомогти!", "love")
        if re.search(r"жарт|анекдот|розсміши|смішн", t):
            return Reply(random.choice(JOKES), "laugh")
        if re.search(r"ти крутий|крутий|круто|класн|супер|молодець|розумн", t):
            return Reply(random.choice(["Знаю, знаю.", "Дякую! Я стараюсь."]), "cool", ["cool"])
        if re.search(r"\b(ого|вау|нічого собі|не може бути)\b", t):
            return Reply(random.choice(["Ого!", "Оце так!"]), "wow", ["wow"])
        if re.search(r"бувай|па па|до побачення|бай", t):
            return Reply("Бувай! Я буду тут, на екрані.", "happy")

        # «відкрий …», якого не знайшлося, — скажемо, що саме не знайшли, і запропонуємо схоже
        r = self._pc(text, t, final=True)
        if r:
            return r
        return Reply("Вибач, не зрозумів. Скажи «що ти вмієш», і я підкажу.", "confused")
