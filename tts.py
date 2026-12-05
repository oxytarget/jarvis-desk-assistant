"""Голос Кубика. Два джерела:

  ElevenLabs — найприродніша українська (модель eleven_multilingual_v2), будь-який голос з акаунта:
               змінна ELEVENLABS_API_KEY; голос — ELEVENLABS_VOICE_ID або вибір на сторінці;
               модель — ELEVENLABS_MODEL (eleven_flash_v2_5 — швидше, eleven_v3 — найвиразніше).
  Microsoft  — безкоштовні нейронні Остап / Поліна (pip install edge-tts).
Текст відповіді надсилається на сервіс синтезу. Без жодного — сторінка говорить голосом браузера.

Звук віддається потоком: синтез починається одразу, як готова відповідь, а браузер
вмикає звук із першого шматка, не чекаючи всього файла.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
import uuid

VOICES = {"uk-UA-OstapNeural": "Остап", "uk-UA-PolinaNeural": "Поліна"}
DEFAULT_RATE = 15    # % швидше за звичайне
DEFAULT_PITCH = 30   # Гц вище — «мультяшний», але не металевий (у ElevenLabs висоти немає — лише темп)
DEBUG = bool(os.environ.get("KUBIK_DEBUG"))

EL_KEY = os.environ.get("ELEVENLABS_API_KEY", "").strip()
EL_MODEL = os.environ.get("ELEVENLABS_MODEL", "").strip() or "eleven_multilingual_v2"
EL_VOICE = os.environ.get("ELEVENLABS_VOICE_ID", "").strip()

try:
    import edge_tts
    EDGE = True
except ImportError:
    edge_tts = None
    EDGE = False
AVAILABLE = EDGE or bool(EL_KEY)

_el_voices: list[dict] | None = None
_el_retry = 0.0


def el_voices() -> list[dict]:
    """Голоси з акаунта ElevenLabs (і додані з бібліотеки, зокрема українські)."""
    global _el_voices, _el_retry
    if not EL_KEY:
        return []
    if _el_voices is None and time.time() >= _el_retry:
        try:
            req = urllib.request.Request("https://api.elevenlabs.io/v1/voices", headers={"xi-api-key": EL_KEY})
            with urllib.request.urlopen(req, timeout=10) as r:
                data = json.loads(r.read())
            _el_voices = [{"id": v["voice_id"], "name": v.get("name", v["voice_id"]),
                           "lang": (v.get("labels") or {}).get("language", ""),
                           "premade": v.get("category") == "premade"} for v in data.get("voices", [])]
            # українські голоси — першими
            _el_voices.sort(key=lambda v: (v["lang"].lower() not in ("uk", "ukrainian"), v["name"]))
        except Exception as e:
            print("ElevenLabs: не вдалося отримати список голосів:", e, flush=True)
            _el_retry = time.time() + 60      # не смикати сервіс щосекунди
            return []
    return _el_voices or []


_PAID_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "elevenlabs_paid_only.json")
try:   # голоси, які ElevenLabs не дає без підписки (дізнаємось із помилки 402) — памʼятаємо між запусками
    PAID_ONLY: set[str] = set(json.load(open(_PAID_FILE, encoding="utf-8")))
except (OSError, ValueError):
    PAID_ONLY = set()


def _mark_paid_only(vid: str):
    PAID_ONLY.add(vid)
    try:
        with open(_PAID_FILE, "w", encoding="utf-8") as f:
            json.dump(sorted(PAID_ONLY), f)
    except OSError:
        pass
PREFERRED = ("Liam", "Will", "Charlie", "Chris", "Callum")   # бадьорі вбудовані голоси — пасують роботу


def _premade_fallback() -> str:
    vs = [v for v in el_voices() if v["premade"] and v["id"] not in PAID_ONLY]
    for name in PREFERRED:
        for v in vs:
            if v["name"].split(" ")[0] == name:
                return v["id"]
    return vs[0]["id"] if vs else ""


# Скінчились кредити ElevenLabs (місячний ліміт) — годину не смикаємо сервіс, говоримо голосом Microsoft
EL_OFF_UNTIL = 0.0


def el_quota_out(detail: str = ""):
    global EL_OFF_UNTIL
    if time.time() > EL_OFF_UNTIL:
        print("ElevenLabs: скінчились кредити — поки що говорю голосом Microsoft (Остап)."
              + (f" {detail[:120]}" if detail else ""), flush=True)
    EL_OFF_UNTIL = time.time() + 3600


def el_ready() -> bool:
    return bool(EL_KEY) and time.time() > EL_OFF_UNTIL


def default_voice() -> str:
    if el_ready():
        if EL_VOICE and EL_VOICE not in PAID_ONLY:
            return "el:" + EL_VOICE
        # український голос з бібліотеки — якщо він доступний на твоєму тарифі; інакше бадьорий вбудований
        uk = next((v["id"] for v in el_voices() if v["lang"].lower() in ("uk", "ukrainian")
                   and v["id"] not in PAID_ONLY), "")
        vid = uk or _premade_fallback()
        if vid:
            return "el:" + vid
    return "uk-UA-OstapNeural"


DEFAULT_VOICE = "uk-UA-OstapNeural"  # Кубик говорить про себе в чоловічому роді


class Job:
    def __init__(self, text: str, voice: str, rate: int, pitch: int):
        self.id = uuid.uuid4().hex[:12]
        self.text, self.voice, self.rate, self.pitch = text, voice, rate, pitch
        self.chunks: list[bytes] = []
        self.words: list[dict] = []
        self.done = threading.Event()
        self.cond = threading.Condition()
        self.error = ""
        self.created = time.time()

    def _push(self, data: bytes):
        with self.cond:
            if not self.chunks and DEBUG:
                print(f"голос: перший звук через {time.time() - self.created:.2f} с", flush=True)
            self.chunks.append(data)
            self.cond.notify_all()

    def _run_eleven(self):
        """ElevenLabs, потоком mp3. Слова з часом не віддає — субтитри тоді показуються цілком.
        Якщо голос вимагає підписки (402) — запам'ятовуємо й одразу говоримо вбудованим голосом."""
        vid = self.voice[3:]
        try:
            self._eleven_request(vid)
        except RuntimeError as e:
            if "paid_plan_required" in str(e) and not self.chunks:
                _mark_paid_only(vid)
                fb = _premade_fallback()
                if fb and fb != vid:
                    print(f"ElevenLabs: голос {vid} лише з підпискою — говорю вбудованим", flush=True)
                    self._eleven_request(fb)
                    return
            raise

    def _eleven_request(self, vid: str):
        body = {"text": self.text, "model_id": EL_MODEL,
                "voice_settings": {"stability": 0.32, "similarity_boost": 0.8, "style": 0.45, "use_speaker_boost": True,
                                   "speed": round(max(0.7, min(1.2, 1 + self.rate / 100)), 2)}}
        req = urllib.request.Request(
            f"https://api.elevenlabs.io/v1/text-to-speech/{vid}/stream?output_format=mp3_44100_128",
            data=json.dumps(body).encode(), method="POST",
            headers={"xi-api-key": EL_KEY, "Content-Type": "application/json", "Accept": "audio/mpeg"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                while True:
                    chunk = r.read(4096)
                    if not chunk:
                        break
                    self._push(chunk)
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            if "quota_exceeded" in detail:
                el_quota_out(detail)
            raise RuntimeError(f"ElevenLabs {e.code}: {detail[:200]}")

    def _run_edge(self):
        com = edge_tts.Communicate(self.text, self.voice, rate=f"{self.rate:+d}%", pitch=f"{self.pitch:+d}Hz",
                                   boundary="WordBoundary")
        for ch in com.stream_sync():
            if ch["type"] == "audio":
                self._push(ch["data"])
            elif ch["type"] == "WordBoundary":
                self.words.append({"o": ch["offset"] // 10_000, "d": ch["duration"] // 10_000, "t": ch["text"]})

    def run(self):
        try:
            if self.voice.startswith("el:"):
                try:
                    self._run_eleven()
                except RuntimeError:
                    if self.chunks or not EDGE or el_ready():
                        raise
                    self.voice = DEFAULT_VOICE      # кредити скінчились — та сама фраза голосом Microsoft
                    self._run_edge()
            else:
                self._run_edge()
            if not self.chunks:
                self.error = "сервіс синтезу не повернув звук"
        except Exception as e:  # немає інтернету тощо
            self.error = str(e) or e.__class__.__name__
            print("Синтез голосу недоступний:", self.error, flush=True)
        finally:
            with self.cond:
                self.done.set()
                self.cond.notify_all()

    def stream(self):
        """Генератор шматків mp3 по мірі синтезу."""
        i = 0
        while True:
            with self.cond:
                while i >= len(self.chunks) and not self.done.is_set():
                    self.cond.wait(timeout=10)
                if i < len(self.chunks):
                    chunk = self.chunks[i]
                    i += 1
                elif self.done.is_set():
                    return
                else:
                    continue
            yield chunk


_jobs: dict[str, Job] = {}
_lock = threading.Lock()


def _clamp(v, lo, hi, default):
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


def start(text: str, voice: str | None = None, rate=None, pitch=None) -> Job:
    """Запускає синтез у фоні й одразу повертає завдання (id для /api/tts/<id>.mp3)."""
    if not AVAILABLE:
        raise RuntimeError("немає голосу: pip install edge-tts або ключ ELEVENLABS_API_KEY")
    text = re.sub(r"\s+", " ", text).strip()
    if voice and voice.startswith("el:") and not el_ready() and EDGE:
        voice = DEFAULT_VOICE                                # ElevenLabs зараз без кредитів
    if voice and voice.startswith("el:") and EL_KEY and re.fullmatch(r"el:[A-Za-z0-9]{8,40}", voice):
        if voice[3:] in PAID_ONLY and _premade_fallback():   # голос лише з підпискою — одразу вбудований
            voice = "el:" + _premade_fallback()
    elif voice in VOICES and EDGE:
        pass
    else:
        voice = default_voice() if (EL_KEY or EDGE) else DEFAULT_VOICE
        if not EDGE and not voice.startswith("el:"):
            raise RuntimeError("немає доступного голосу")
    job = Job(text, voice, _clamp(rate, -30, 60, DEFAULT_RATE), _clamp(pitch, -30, 80, DEFAULT_PITCH))
    with _lock:
        now = time.time()
        for k in [k for k, j in _jobs.items() if now - j.created > 300]:
            del _jobs[k]
        _jobs[job.id] = job
    threading.Thread(target=job.run, daemon=True).start()
    return job


def get(job_id: str) -> Job | None:
    with _lock:
        return _jobs.get(job_id)


def prewarm():
    """Перший запит до сервісу повільніший (DNS/TLS) — робимо його заздалегідь."""
    if EL_KEY:
        el_voices()                       # заздалегідь отримати список голосів ElevenLabs
    if EDGE:
        j = start("Так.", "uk-UA-OstapNeural")
        j.done.wait(15)
