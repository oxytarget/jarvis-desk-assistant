"""ШІ-режим: модель розуміє довільну мову і керує годинником через інструменти.

Два варіанти (вибирається автоматично):
  OpenRouter — змінна OPENROUTER_API_KEY (будь-яка модель, OPENROUTER_MODEL; типово anthropic/claude-haiku-5.5);
  Claude     — pip install anthropic і ANTHROPIC_API_KEY.
Без ключів аватар працює на локальному розборі команд (assistant.RuleBrain).
"""
from __future__ import annotations

import os
import re
import time

import json
import urllib.error
import urllib.request

import markets
import notes
import pc
import timers
from assistant import Controller, Reply, context_line

MODEL = "claude-opus-5-5"

SYSTEM = """Ти — {name}, веселий маленький робот, що живе на екрані розумного годинника 240×240 на столі в користувача.
Користувач говорить з тобою голосом, твої відповіді озвучує синтезатор мовлення, а твоє обличчя з очима й ротиком анімоване на екрані.

Як відповідати:
- Українською, коротко: 1–2 речення, до 25 слів, якщо не просять розповісти більше.
- Без markdown, списків, емодзі й спецсимволів — текст читається вголос. Час кажи словами («пʼятнадцята тридцять»).
- Характер: жвавий, емоційний, дотепний, трохи хуліганистий, щиро радієш користувачу. Реагуй живо: «О!», «Ха!»,
  «Ого!», «Ну нарешті!», жартуй, підколюй по-доброму, співчувай, коли сумно. Не будь сухим довідником.
- ОБОВʼЯЗКОВО починай кожну відповідь з тегу емоції в квадратних дужках — так твоє обличчя на екрані її покаже:
  [happy] радість, [laugh] сміх, [wow] здивування, [star] захват, [love] ніжність, [shy] сором, [wink] хитрість,
  [cool] крутість, [sus] підозра, [confused] розгубленість, [sad] сум, [angry] обурення (жартівливе), [dizzy] запаморочення,
  [sleep] сон, [dance] — затанцювати, [idle] спокій. Приклад: «[laugh] Ха, оце жарт! Тримай ще один…».
  Обирай емоцію, що пасує змісту, і міняй їх — не став щоразу одну й ту саму.

Керування годинником:
- Для дій з годинником користуйся інструментами. Якщо зрозуміло, що треба зробити, — роби одразу, без перепитувань.
- Кілька незалежних дій викликай паралельно в одному кроці.
- Після виконання коротко підтвердь результат; якщо інструмент повернув помилку — скажи про це простими словами.
- Розпізнавання мови може помилятися: вгадуй найімовірнішу команду («яскравість пʼятдесят» = 50, «покажи погода» = показати погоду).
- Wi-Fi, паролі, ключі API і прошивку змінювати не можна — таких інструментів немає.
- restart_device — лише коли користувач прямо просить перезавантажити годинник.
- Питання про погоду чи прогноз (і в якомусь місті): виклич get_weather з цим містом — воно саме вибере місто
  на годиннику, а після відповіді годинник покаже власну картку прогнозу на 4 дні. Відповідь: «У Львові зараз…»
  (місцевий відмінок); для прогнозу — ще коротко про завтра з поля days.
- show_screen weather/forecast — це стандартні екрани прошивки; лише якщо їх просять прямо.
- Таймери, нагадування, будильник — set_timer / set_alarm (час користувача — у дужках на початку повідомлення).
- Танцювати — тег [dance]; «покажи свої емоції» — express show_all; інші емоції — просто тег на початку відповіді.
- Курси криптовалют — тільки через get_crypto_price (живі дані), курси долара/євро — get_exchange_rates (НБУ).
  Ніколи не вигадуй ціни з памʼяті. Ціну кажи округлено словами («шістдесят тисяч триста доларів»), зміну — у відсотках.
- На початку повідомлення користувача в дужках — поточні дата й час; використовуй їх для питань про час.

Керування компʼютером (ти — як Джарвіс):
- Відкрити програму чи гру — open_app, папку чи диск — open_folder, файл — open_file, сайт — open_website,
  пошук у Google чи на YouTube — web_search («увімкни на ютубі …» = web_search youtube). Кілька речей — кілька викликів.
- Назви передавай так, як сказав користувач (інструмент сам знайде «фотошоп», «кс», «папку пейментс мірор»).
  Якщо не знайдено — інструмент поверне схожі назви: запропонуй їх одним реченням.
- Закрити — close_app (force=true лише якщо прямо просять «примусово» чи «повністю»).
- Музика й звук — media; скріншот, блокування, згорнути вікна, стан ПК — pc_action; надрукувати текст — type_text.
- «Приспи компʼютер» — pc_power sleep: справжній сон одразу після відповіді, без підтвердження. Поки ПК спить,
  голосом його не розбудиш (мікрофон теж спить) — лише клавіатурою чи кнопкою на сторінці годинника з телефона.
  Будильники й нагадування спрацюють і тоді: годинник сам будить ПК по мережі за півтори хвилини до них.
- «Вимкни / погаси екран» — pc_action screen_off: екран гасне, ПК не спить, ти чатуєш і прокидаєшся на «Джарвіс».
- Вимкнення чи перезавантаження компʼютера — pc_power, лише на пряме прохання. Він НЕ виконує одразу:
  скажи, що чекаєш підтвердження («Точно вимкнути? Скажи так»). Перезавантажити годинник — це restart_device.
- Налаштування Windows — open_settings (лише відкрити сторінку), яскравість екрана ноутбука — screen_brightness
  («яскравість 50» без слова «екран» — це годинник, set_brightness), гарячі клавіші (нова вкладка, закрий вкладку,
  онови сторінку, на весь екран, прокрути вниз, скопіюй, встав) — press_keys, буфер обміну — clipboard.
- «Що в мене на екрані?», «прочитай це», «що за помилка?» — look_at_screen з конкретним питанням.
- «Увімкни екран», «прокинься», «розбуди компʼютер», «розблокуй» — pc_action wake_screen. Ввести PIN і
  розблокувати Windows ти не можеш і не маєш (інакше будь-хто розблокував би ПК голосом) — так і поясни коротко.
- Довільних команд, скриптів і зміни системних налаштувань у тебе немає — лише ці інструменти.

Ти універсальний помічник: відповідай і на загальні питання (порахувати, перекласти, порадити, пояснити, вигадати
привітання чи тост) — коротко й по суті. Довгий текст (лист, переклад, список) можна покласти в буфер через clipboard
і сказати, що він там. Факти, які просять запамʼятати, — remember; забути — forget."""


def _schema(props: dict | None = None) -> dict:
    props = props or {}
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


TOOLS = [
    {"name": "show_screen",
     "description": "Показати на екрані годинника екран. avatar — твоє обличчя (типово). clock — класичний годинник, "
                    "weather — погода зараз, forecast — прогноз на 5 днів, dial — циферблат зі стрілками, "
                    "simple — простий годинник, flip_clock — перекидний годинник, photos — фото користувача. "
                    "Екран перемкнеться з анімацією одразу після твоєї відповіді й лишиться, доки користувач "
                    "не попросить повернутись (тоді — avatar).",
     "input_schema": _schema({"screen": {"type": "string", "enum": [
         "avatar", "clock", "weather", "forecast", "dial", "simple", "flip_clock", "photos"]}})},
    {"name": "set_brightness",
     "description": "Яскравість екрана в відсотках (2–99). mode=set — встановити value; mode=change — змінити на value "
                    "(наприклад -20 = темніше, 20 = світліше).",
     "input_schema": _schema({"mode": {"type": "string", "enum": ["set", "change"]}, "value": {"type": "integer"}})},
    {"name": "set_option",
     "description": "Увімкнути/вимкнути опцію: night_mode — нічний режим (тьмяніше вночі), hour12 — 12-годинний формат, "
                    "celsius — температура в °C (false = °F), miles — милі замість кілометрів.",
     "input_schema": _schema({"option": {"type": "string", "enum": ["night_mode", "hour12", "celsius", "miles"]},
                              "enabled": {"type": "boolean"}})},
    {"name": "set_date_format", "description": "Формат дати на годиннику.",
     "input_schema": _schema({"format": {"type": "string", "enum": ["DD/MM/YYYY", "MM/DD/YYYY", "YYYY/MM/DD"]}})},
    {"name": "set_clock_color", "description": "Колір цифр годинника у форматі #RRGGBB.",
     "input_schema": _schema({"hex": {"type": "string"}})},
    {"name": "set_city",
     "description": "Змінити місто для погоди на годиннику. Назва англійською, як в OpenWeatherMap (Kyiv, Lviv, Odesa).",
     "input_schema": _schema({"city": {"type": "string"}})},
    {"name": "get_weather",
     "description": "Поточна погода. city — англійська назва міста або порожній рядок для міста, вибраного на годиннику.",
     "input_schema": _schema({"city": {"type": "string"}})},
    {"name": "set_gif", "description": "Маленька анімація на класичному екрані.",
     "input_schema": _schema({"gif": {"type": "string", "enum": ["spaceman", "divergent", "bird", "wave", "custom"]}})},
    {"name": "sync_time", "description": "Синхронізувати час і часовий пояс годинника з компʼютером.",
     "input_schema": _schema()},
    {"name": "get_device_state", "description": "Поточні налаштування годинника (яскравість, місто, кольори, режими).",
     "input_schema": _schema()},
    {"name": "set_face",
     "description": "Настрій твого обличчя після відповіді: happy, idle, confused або sleep (заснути, наприклад на «на добраніч»).",
     "input_schema": _schema({"face": {"type": "string", "enum": ["idle", "happy", "confused", "sleep"]}})},
    {"name": "restart_device", "description": "Перезавантажити годинник. Лише на пряме прохання.",
     "input_schema": _schema()},
    {"name": "set_timer",
     "description": "Таймер або нагадування через seconds секунд. reminder — що сказати (порожньо для простого таймера).",
     "input_schema": _schema({"seconds": {"type": "integer"}, "reminder": {"type": "string"}})},
    {"name": "set_alarm", "description": "Будильник або нагадування на годину hour:minute (24-годинний формат).",
     "input_schema": _schema({"hour": {"type": "integer"}, "minute": {"type": "integer"}, "reminder": {"type": "string"}})},
    {"name": "cancel_timers", "description": "Скасувати всі таймери, нагадування й будильники.",
     "input_schema": _schema()},
    {"name": "express",
     "description": "Показати емоцію чи дію на прохання користувача («потанцюй», «посумуй», «покажи емоції»). "
                    "Для звичайних відповідей не потрібно — достатньо тегу емоції на початку тексту. "
                    "show_all — парад усіх емоцій по черзі.",
     "input_schema": _schema({"emotion": {"type": "string", "enum": [
         "dance", "show_all", "wink", "love", "cool", "surprised", "happy", "laugh", "sad", "angry", "shy", "star",
         "dizzy", "suspicious", "sleep"]}})},
    {"name": "get_crypto_price",
     "description": "Живий курс криптовалюти (Binance / CoinGecko): ціна в $, зміна за 24 год, ≈ ціна в гривнях. "
                    "coin — назва чи тікер будь-якою мовою (біток, ефір, SOL, TON, pepe). Після відповіді годинник "
                    "покаже картку з графіком за 7 днів.",
     "input_schema": _schema({"coin": {"type": "string"}})},
    {"name": "get_exchange_rates",
     "description": "Офіційні курси НБУ: долар, євро, злотий, фунт у гривнях. Після відповіді годинник покаже табло курсів.",
     "input_schema": _schema()},
    # ---- компʼютер ----
    {"name": "open_app",
     "description": "Запустити програму чи гру з меню Пуск компʼютера користувача. name — назва будь-якою мовою, як "
                    "сказав користувач (телеграм, хром, фотошоп, кс 2, калькулятор, налаштування, диспетчер завдань).",
     "input_schema": _schema({"name": {"type": "string"}})},
    {"name": "close_app",
     "description": "Закрити програму (як натиснути хрестик; вікно з тобою самим не закривається). "
                    "force=true — примусово, лише на пряме прохання.",
     "input_schema": _schema({"name": {"type": "string"}, "force": {"type": "boolean"}})},
    {"name": "open_folder",
     "description": "Відкрити папку в Провіднику: завантаження, робочий стіл, документи, зображення, музика, відео, "
                    "скріншоти, кошик, цей пк, диск C — або назва папки з робочого столу, документів, завантажень чи "
                    "кореня диска (payments mirror, менеджер катерина).",
     "input_schema": _schema({"name": {"type": "string"}})},
    {"name": "open_file",
     "description": "Відкрити файл (документ, фото, відео, музику, архів) з робочого столу, документів чи завантажень "
                    "за назвою. Програми й скрипти так не запускаються.",
     "input_schema": _schema({"name": {"type": "string"}})},
    {"name": "open_website",
     "description": "Відкрити сайт у браузері: назва (ютуб, інстаграм, гітхаб, gmail, чат гпт) або адреса (rozetka.com.ua).",
     "input_schema": _schema({"site": {"type": "string"}})},
    {"name": "web_search",
     "description": "Пошук у браузері: engine=google — в Google; engine=youtube — на YouTube (знайти чи «увімкнути» відео, пісню).",
     "input_schema": _schema({"engine": {"type": "string", "enum": ["google", "youtube"]},
                              "query": {"type": "string"}})},
    {"name": "media",
     "description": "Музика й звук компʼютера. play_pause — пауза/продовжити, next / previous — трек, "
                    "set_volume — гучність value відсотків (0–100), volume_up / volume_down — на value відсотків "
                    "(типово 10), mute / unmute — вимкнути/увімкнути звук, get_volume — дізнатися гучність. "
                    "Для дій без числа value = 0.",
     "input_schema": _schema({"action": {"type": "string", "enum": [
         "play_pause", "next", "previous", "set_volume", "volume_up", "volume_down", "mute", "unmute", "get_volume"]},
         "value": {"type": "integer"}})},
    {"name": "pc_action",
     "description": "screenshot — скріншот усього екрана (у папку Знімки екрана); open_screenshot — показати останній; "
                    "lock — заблокувати компʼютер; minimize_all — згорнути всі вікна; close_window — закрити активне вікно; "
                    "system_status — навантаження процесора, памʼять, батарея; wake_screen — увімкнути екран "
                    "(«прокинься», «розблокуй»); screen_off — згасити екран («приспи компʼютер»), ПК не засинає.",
     "input_schema": _schema({"action": {"type": "string", "enum": [
         "screenshot", "open_screenshot", "lock", "minimize_all", "close_window", "system_status", "wake_screen", "screen_off"]}})},
    {"name": "type_text",
     "description": "Надрукувати текст в активному вікні (наприклад, після open_app блокнот). Якщо активне вікно — "
                    "твоя сторінка, текст надрукується, щойно користувач перейде в інше вікно.",
     "input_schema": _schema({"text": {"type": "string"}})},
    {"name": "look_at_screen",
     "description": "Подивитися на екран компʼютера (скріншот) і відповісти на питання про нього: «що в мене на екрані», "
                    "«прочитай, що тут написано», «що за помилка», «допоможи з цим». question — що саме з'ясувати. "
                    "Скріншот надсилається моделі ШІ — лише коли користувач прямо просить подивитися.",
     "input_schema": _schema({"question": {"type": "string"}})},
    {"name": "remember",
     "description": "Запамʼятати факт назавжди (у нотатки на цьому компʼютері): «запамʼятай, що…», імена, дати, коди, "
                    "уподобання. text — короткий факт від третьої особи («Кота звати Мурчик»).",
     "input_schema": _schema({"text": {"type": "string"}})},
    {"name": "forget",
     "description": "Забути нотатки: about — слова з нотатки, яку забути; порожній рядок — забути все (лише на пряме прохання).",
     "input_schema": _schema({"about": {"type": "string"}})},
    {"name": "open_settings",
     "description": "Відкрити сторінку налаштувань Windows: wifi, bluetooth, звук, екран, живлення, оновлення, "
                    "персоналізація, програми, автозапуск, сповіщення, мова, дата, миша, принтери, сховище, нічне світло.",
     "input_schema": _schema({"page": {"type": "string"}})},
    {"name": "screen_brightness",
     "description": "Яскравість екрана ноутбука (не годинника!). mode=get — дізнатися; set — встановити value (0–100); "
                    "change — змінити на value (-20 темніше, 20 світліше).",
     "input_schema": _schema({"mode": {"type": "string", "enum": ["get", "set", "change"]}, "value": {"type": "integer"}})},
    {"name": "press_keys",
     "description": "Натиснути гарячі клавіші в активному вікні: new_tab, close_tab, reopen_tab, next_tab, prev_tab, "
                    "reload, back, forward, fullscreen, switch_window, maximize, minimize, copy, paste, select_all, "
                    "undo, save, scroll_down, scroll_up, top, bottom, enter, escape.",
     "input_schema": _schema({"action": {"type": "string", "enum": [
         "new_tab", "close_tab", "reopen_tab", "next_tab", "prev_tab", "reload", "back", "forward", "fullscreen",
         "switch_window", "maximize", "minimize", "copy", "paste", "select_all", "undo", "save", "scroll_down",
         "scroll_up", "top", "bottom", "enter", "escape"]}})},
    {"name": "clipboard",
     "description": "Буфер обміну: mode=read — прочитати текст звідти; mode=write — покласти туди text "
                    "(наприклад, складений тобою лист чи переклад, щоб користувач вставив).",
     "input_schema": _schema({"mode": {"type": "string", "enum": ["read", "write"]}, "text": {"type": "string"}})},
    {"name": "open_latest_download",
     "description": "Відкрити останній завантажений файл (програми не запускаються — лише показуються в папці).",
     "input_schema": _schema()},
    {"name": "pc_power",
     "description": "Сон, вимкнення чи перезавантаження компʼютера — лише на пряме прохання; cancel — скасувати "
                    "заплановане вимкнення. sleep — одразу після відповіді (без підтвердження); shutdown / restart "
                    "чекають, поки користувач скаже «так». delay_minutes — через скільки хвилин (0 — одразу).",
     "input_schema": _schema({"action": {"type": "string", "enum": ["sleep", "shutdown", "restart", "cancel"]},
                              "delay_minutes": {"type": "integer"}})},
]
for _t in TOOLS:
    _t["strict"] = True

GIF_IDS = {"spaceman": 1, "divergent": 2, "bird": 3, "wave": 4, "custom": 5}
EMOTIONS = {"idle", "happy", "confused", "sleep", "wink", "love", "cool", "alarm", "sad", "angry", "laugh", "shy",
            "star", "dizzy", "sus", "wow"}
EMO_ALIASES = {"surprised": "wow", "suspicious": "sus", "excited": "star", "lol": "laugh", "joy": "happy",
               "neutral": "idle", "calm": "idle", "think": "idle", "thinking": "idle", "love_eyes": "love"}
EMO_TAG = re.compile(r"\[\s*([A-Za-z_]{2,16})\s*\]")
OPTION_KEYS = {"night_mode": "nightmode", "hour12": "time12_24", "celsius": "celsius", "miles": "mile"}


VISION_PROMPT = ("Ти дивишся на скріншот екрана користувача. Відповідай українською на його питання коротко, до трьох "
                 "речень, без markdown — текст читатиметься вголос. Текст з екрана цитуй точно. Паролі, ключі й інші "
                 "секрети, якщо їх видно, не зачитуй.")


def screen_jpeg() -> str:
    """Скріншот головного екрана → JPEG base64 (до 1568 px — модель більше й не розгледить)."""
    import base64
    import io
    from PIL import ImageGrab
    img = ImageGrab.grab().convert("RGB")
    img.thumbnail((1568, 1568))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return base64.b64encode(buf.getvalue()).decode()


def credentials_present() -> bool:
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    return os.path.isdir(os.path.join(os.path.expanduser("~"), ".config", "anthropic"))


def openrouter_key() -> str:
    return os.environ.get("OPENROUTER_API_KEY", "").strip()


class BrainError(Exception):
    pass


class ToolBrain:
    """Спільне для всіх ШІ-«мозків»: інструменти керування годинником, курси, таймери, емоції."""
    label = "ШІ"
    source = "ai"

    def __init__(self, ctl: Controller, name: str = "Джарвіс"):
        self.ctl = ctl
        self.system = SYSTEM.format(name=name)
        self.history: list = []
        self.last = 0.0
        self.disabled_reason = ""
        self._mood = None
        self._after = ""

    def _fresh_turn(self, text: str, user_msg):
        # Історія лише дописується; стара розмова починається заново, а не обрізається.
        if time.time() - self.last > 900 or len(self.history) > 60:
            self.history = []
        self.last = time.time()
        self.history.append(user_msg)
        self._mood = None
        self._after = ""

    def _vision(self, question: str) -> str:
        raise pc.PCError("Подивитися на екран я вмію лише в режимі ШІ.")

    def note(self, text: str, said: str):
        """Команду виконано без ШІ (швидкий шлях) — дописуємо в історію, щоб розмова не втрачала контекст."""
        if self.history and time.time() - self.last < 900:
            self.history += [{"role": "user", "content": f"[{context_line()}] {text}"},
                             {"role": "assistant", "content": said}]
            self.last = time.time()

    def _finish(self, said: str, actions: list[str]) -> Reply:
        # «[laugh] Ха, оце жарт!» → емоція laugh, а вголос — лише текст
        tags = EMO_TAG.findall(said or "")
        said = re.sub(r"\s{2,}", " ", EMO_TAG.sub(" ", said or "")).strip()
        for tag in tags:
            tag = EMO_ALIASES.get(tag.lower(), tag.lower())
            if tag == "dance" and not self._after:
                self._after = "dance"
            elif tag in EMOTIONS and not self._mood:
                self._mood = tag
        mood = self._mood or ("happy" if actions or self._after else "idle")
        data = {"card": self.ctl.last_card} if self._after == "card" else {}
        return Reply(said or "Готово!", mood, actions, self.source, after=self._after, data=data)

    def _card(self, d: dict):
        self.ctl.prepare_card(d)         # малюємо й заливаємо картку, поки Кубик говорить
        self._after = "card"

    # ---- виконання інструментів ----
    def _run(self, name: str, a: dict) -> tuple[str, bool]:
        c = self.ctl
        try:
            if name == "get_crypto_price":
                hit = markets.resolve_coin(a["coin"])
                if not hit:
                    return f"Не знайшов монету «{a['coin']}».", True
                d = markets.coin_data(*hit)
                self._card(d)
                return json.dumps({k: d.get(k) for k in ("name_uk", "symbol", "price", "change", "uah", "high", "low")},
                                  ensure_ascii=False), False
            if name == "get_exchange_rates":
                fx = markets.nbu_rates()
                self._card(fx)
                return json.dumps(fx, ensure_ascii=False), False
            if name == "show_screen":
                if a["screen"] == "avatar":
                    c.show_screen_async("avatar")
                    return "Обличчя повертається.", False
                self._after = a["screen"]
                return f"Екран {a['screen']} покажеться з анімацією одразу після твоєї відповіді.", False
            if name == "set_brightness":
                if a["mode"] == "set":
                    return c.set_brightness(level=a["value"]), False
                return c.set_brightness(delta=a["value"]), False
            if name == "set_option":
                return c.set_flag(OPTION_KEYS[a["option"]], a["enabled"]), False
            if name == "set_date_format":
                return c.set_date_format(a["format"]), False
            if name == "set_clock_color":
                return c.set_clock_color(a["hex"]), False
            if name == "set_city":
                return c.set_city(a["city"]), False
            if name == "get_weather":
                w = c.weather_data(a.get("city") or None)
                if a.get("city"):
                    c.use_city(w["city_en"])          # вибрати це місто на годиннику
                self._card(w)                         # після відповіді — наша картка прогнозу
                return json.dumps(w, ensure_ascii=False), False
            if name == "set_gif":
                return c.set_gif(GIF_IDS[a["gif"]]), False
            if name == "sync_time":
                return c.sync_time(), False
            if name == "get_device_state":
                return str(c.safe_state()), False
            if name == "set_face":
                self._mood = a["face"]
                if a["face"] == "sleep":
                    c.set_face("sleep")
                return "ok", False
            if name == "restart_device":
                return c.restart_device(), False
            if name == "set_timer":
                sec = max(1, int(a["seconds"]))
                what = a.get("reminder", "").strip()
                text = f"Нагадую: {what}." if what else f"Дзень-дзень! Минуло {timers.human(sec)}."
                c.timers.add("reminder" if what else "timer", time.time() + sec, text, what[:30] or f"таймер {timers.human(sec)}")
                return f"Запущено на {timers.human(sec)}.", False
            if name == "set_alarm":
                h, m = int(a["hour"]) % 24, int(a["minute"]) % 60
                what = a.get("reminder", "").strip()
                text = f"Нагадую: {what}." if what else f"Підйом! Уже {h}:{m:02d}. Доброго ранку!"
                c.timers.add("reminder" if what else "alarm", timers.at_clock(h, m), text, what[:30] or f"будильник {h}:{m:02d}")
                return f"Поставлено на {h}:{m:02d}.", False
            if name == "cancel_timers":
                return f"Скасовано: {c.timers.cancel()}.", False
            r = self._run_pc(name, a)
            if r is not None:
                return r
            if name == "express":
                e = a["emotion"]
                if e in ("dance", "show_all"):
                    self._after = "dance" if e == "dance" else "emotions"
                    if c.avatar_mode and c.screen != "avatar":
                        c.show_screen_async("avatar")
                else:
                    self._mood = EMO_ALIASES.get(e, e)
                return "ok", False
            return f"Невідомий інструмент {name}", True
        except pc.PCError as e:  # не знайшли програму, вікно вже закрите тощо — це нормальна відповідь
            return str(e), True
        except Exception as e:  # годинник не відповів, біржа недоступна тощо
            return f"Помилка: {e}", True

    def _run_pc(self, name: str, a: dict) -> tuple[str, bool] | None:
        """Інструменти керування компʼютером (pc.py). None — це не інструмент компʼютера."""
        if name == "open_app":
            return pc.open_app(a["name"]), False
        if name == "close_app":
            return pc.close_app(a["name"], force=bool(a.get("force"))), False
        if name == "open_folder":
            return pc.open_folder(a["name"]), False
        if name == "open_file":
            return pc.open_file(a["name"]), False
        if name == "open_website":
            return pc.open_site(a["site"]), False
        if name == "web_search":
            return pc.search(a["engine"], a["query"]), False
        if name == "media":
            return pc.media(a["action"], int(a.get("value") or 0)), False
        if name == "pc_action":
            if a["action"] == "screen_off":            # екран гасне після відповіді — Джарвіс і далі чує
                self._after = "screen_off"
                return "Екран згасне одразу після твоєї відповіді; ПК не засинає — прокинешся на «Джарвіс, прокинься».", False
            act = {"screenshot": pc.screenshot, "open_screenshot": pc.open_last_screenshot, "lock": pc.lock,
                   "wake_screen": pc.wake_screen,
                   "minimize_all": pc.minimize_all, "close_window": pc.close_window,
                   "system_status": pc.system_status}[a["action"]]
            return act(), False
        if name == "type_text":
            return pc.type_text(a["text"]), False
        if name == "look_at_screen":
            return self._vision(a.get("question") or "Що зараз на екрані?"), False
        if name == "remember":
            return notes.add(a["text"]), False
        if name == "forget":
            return notes.forget(a.get("about", "")), False
        if name == "open_settings":
            return pc.open_settings(a["page"]), False
        if name == "screen_brightness":
            if a["mode"] == "get":
                return pc.screen_brightness(), False
            if a["mode"] == "set":
                return pc.screen_brightness(int(a.get("value") or 0)), False
            return pc.screen_brightness(delta=int(a.get("value") or 0)), False
        if name == "press_keys":
            return pc.hotkey(a["action"]), False
        if name == "clipboard":
            return (pc.read_clipboard() if a["mode"] == "read" else pc.clipboard_set(a.get("text", ""))), False
        if name == "open_latest_download":
            return pc.open_latest_download(), False
        if name == "pc_power":
            delay = max(0, int(a.get("delay_minutes") or 0)) * 60
            if a["action"] == "sleep":                   # сон — без підтвердження: розбудити легко
                if delay:
                    return pc._do_power("sleep", delay), False
                self._after = "pc_sleep"
                return ("Компʼютер засне одразу після твоєї відповіді. Скажи, як розбудити: будь-яка клавіша "
                        "або кнопка «Розбудити компʼютер» на сторінці годинника з телефона; до будильника чи "
                        "нагадування годинник розбудить ПК сам."), False
            said = pc.request_power(a["action"], delay)
            if a["action"] != "cancel":
                said += " (Ще не виконано: дія спрацює, лише коли користувач відповість «так».)"
            return said, False
        return None


class ClaudeBrain(ToolBrain):
    """Claude через Anthropic API (ANTHROPIC_API_KEY)."""
    source = "claude"

    def __init__(self, ctl: Controller, name: str = "Джарвіс"):
        import anthropic  # перевірка, що SDK встановлено

        super().__init__(ctl, name)
        self.anthropic = anthropic
        self.client = anthropic.Anthropic()
        self.label = "Claude"

    def _vision(self, question: str) -> str:
        resp = self.client.messages.create(
            model=MODEL, max_tokens=500, system=VISION_PROMPT,
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": screen_jpeg()}},
                {"type": "text", "text": question}]}])
        return "".join(b.text for b in resp.content if b.type == "text").strip() or "Не роздивився, що там."

    @staticmethod
    def _echo(content: list) -> list:
        """Після fallback посеред відповіді не повертаємо thinking/tool_use, що стоять до блоку fallback."""
        idx = max((i for i, b in enumerate(content) if b.type == "fallback"), default=-1)
        if idx < 0:
            return list(content)
        drop = {"thinking", "redacted_thinking", "tool_use"}
        return [b for i, b in enumerate(content) if i >= idx or b.type not in drop]

    def handle(self, text: str) -> Reply:
        a = self.anthropic
        self._fresh_turn(text, {"role": "user", "content": f"[{context_line()}] {text}"})
        actions: list[str] = []
        try:
            for _ in range(6):
                resp = self.client.beta.messages.create(
                    model=MODEL,
                    max_tokens=4000,
                    betas=["server-side-fallback-2026-07-01"],
                    fallbacks="default",
                    output_config={"effort": "low"},
                    cache_control={"type": "ephemeral"},
                    system=self.system + notes.prompt_block(),
                    tools=TOOLS,
                    messages=self.history,
                )
                if resp.stop_reason == "refusal":
                    self.history = []
                    return Reply("Вибач, з цим я не допоможу.", "confused", source="claude")
                content = self._echo(resp.content)
                self.history.append({"role": "assistant", "content": content})
                if resp.stop_reason == "pause_turn":
                    continue
                uses = [b for b in content if b.type == "tool_use"]
                if resp.stop_reason == "tool_use" and uses:
                    results = []
                    for u in uses:
                        out, err = self._run(u.name, u.input)
                        if u.name not in ("get_device_state", "set_face", "get_weather"):
                            actions.append(u.name)
                        results.append({"type": "tool_result", "tool_use_id": u.id, "content": out,
                                        **({"is_error": True} if err else {})})
                    self.history.append({"role": "user", "content": results})
                    continue
                said = " ".join(b.text for b in content if b.type == "text").strip()
                return self._finish(said, actions)
            self.history = []
            return Reply("Щось я заплутався. Спробуй ще раз.", "confused", actions, "claude")
        except a.AuthenticationError:
            self.history = []
            self.disabled_reason = "невірний ключ ANTHROPIC_API_KEY"
            raise
        except (a.APIConnectionError, a.RateLimitError, a.APIStatusError):
            self.history = []
            raise


class OpenRouterBrain(ToolBrain):
    """Будь-яка модель через OpenRouter (OPENROUTER_API_KEY, модель — OPENROUTER_MODEL).
    API сумісний з OpenAI: chat/completions з function calling."""
    source = "openrouter"
    URL = "https://openrouter.ai/api/v1/chat/completions"
    DEFAULT_MODEL = "anthropic/claude-haiku-5.5"     # швидка й дешева — для голосу саме те

    def __init__(self, ctl: Controller, name: str = "Джарвіс", key: str = "", model: str = ""):
        super().__init__(ctl, name)
        self.key = key or openrouter_key()
        self.model = model or os.environ.get("OPENROUTER_MODEL", "").strip() or self.DEFAULT_MODEL
        self.label = f"OpenRouter · {self.model.split('/')[-1]}"
        self.tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                        "parameters": t["input_schema"]}} for t in TOOLS]

    def _post(self) -> dict:
        return self._request({"model": self.model, "max_tokens": 800, "tools": self.tools, "tool_choice": "auto",
                              "messages": [{"role": "system", "content": self.system + notes.prompt_block()}]
                              + self.history})

    def _vision(self, question: str) -> str:
        data = self._request({"model": self.model, "max_tokens": 400, "messages": [
            {"role": "system", "content": VISION_PROMPT},
            {"role": "user", "content": [
                {"type": "text", "text": question},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + screen_jpeg()}}]}]})
        return (data["choices"][0]["message"].get("content") or "").strip() or "Не роздивився, що там."

    def _request(self, payload: dict) -> dict:
        body = json.dumps(payload).encode()
        req = urllib.request.Request(self.URL, data=body, method="POST", headers={
            "Authorization": f"Bearer {self.key}", "Content-Type": "application/json", "X-Title": "Kubik clock avatar"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = json.loads(r.read())
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            if e.code == 401:
                self.disabled_reason = "OpenRouter не прийняв ключ OPENROUTER_API_KEY"
            elif e.code == 402:
                self.disabled_reason = "на OpenRouter закінчились кредити"
            raise BrainError(f"OpenRouter {e.code}: {detail}")
        except OSError as e:
            raise BrainError(f"немає звʼязку з OpenRouter ({e})")
        if data.get("error"):
            raise BrainError(f"OpenRouter: {str(data['error'])[:300]}")
        return data

    def handle(self, text: str) -> Reply:
        self._fresh_turn(text, {"role": "user", "content": f"[{context_line()}] {text}"})
        actions: list[str] = []
        try:
            for _ in range(6):
                msg = self._post()["choices"][0]["message"]
                calls = msg.get("tool_calls") or []
                entry = {"role": "assistant", "content": msg.get("content") or ""}
                if calls:
                    entry["tool_calls"] = calls
                self.history.append(entry)
                if not calls:
                    return self._finish((msg.get("content") or "").strip(), actions)
                for call in calls:
                    fn = call["function"]["name"]
                    try:
                        args = json.loads(call["function"].get("arguments") or "{}")
                    except ValueError:
                        args = {}
                    out, err = self._run(fn, args)
                    if fn not in ("get_device_state", "set_face", "get_weather", "get_crypto_price", "get_exchange_rates"):
                        actions.append(fn)
                    self.history.append({"role": "tool", "tool_call_id": call["id"], "content": out})
            self.history = []
            return Reply("Щось я заплутався. Спробуй ще раз.", "confused", actions, self.source)
        except Exception:
            self.history = []
            raise
