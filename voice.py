"""Джарвіс без браузера: мікрофон → розпізнавання (Google, як у Chrome) → мозок → голос із динаміків,
а обличчя з ротом у такт голосу — на годиннику з прошивкою Джарвіса.

Мікрофон слухає завжди, навіть коли Джарвіс говорить: «стоп» чи імʼя його перебивають, а власне
відлуння з колонок відсіюється (почуте, що збігається з його ж фразою, — це він сам).
"""
from __future__ import annotations

import json
import os
import queue
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request

import numpy as np
import sounddevice as sd

import power
import tts

try:
    import speech_recognition as sr
except ImportError:            # pip install SpeechRecognition
    sr = None

MIC_RATE = 16000
BLOCK = 480                    # 30 мс
OUT_RATE = 22050               # ElevenLabs pcm_22050
STOP_RE = re.compile(r"^(стоп|досить|зачекай|почекай|тихо|стій|хвилинку|хватит|замовкни)$")
NAME_RE = re.compile(r"^(джарв|джерв|жарв|jarvis|кубик)", re.I)
WAKE_RE = re.compile(r"(^|[ ,.!?])(джарв|джерв|жарв|jarvis|кубик)|прокинь|прокидайся|увімкни екран|розбуди")
MOOD_HOLD = {"happy": 2.2, "confused": 2.2, "wink": 4, "love": 4.5, "cool": 5, "alarm": 3, "sad": 4.5,
             "angry": 3.5, "laugh": 3.2, "shy": 4, "star": 3.8, "dizzy": 3.8, "sus": 3.5, "wow": 2.8}
EMO_SHOW = ["happy", "laugh", "wow", "star", "love", "shy", "wink", "cool", "sus", "confused", "sad", "angry",
            "dizzy", "sleep"]


def words(s: str) -> list[str]:
    s = (s or "").lower().replace("’", "").replace("'", "").replace("ʼ", "")
    return re.findall(r"[a-zа-яіїєґ0-9]+", s)


# ---------------------------------------------------------------------------
# Звуки: дзвіночок і біт для танцю (той самий, що грала сторінка)
# ---------------------------------------------------------------------------
def _midi(n: float) -> float:
    return 440.0 * 2 ** ((n - 69) / 12)


def chime() -> np.ndarray:
    t_total = 2.0
    out = np.zeros(int(OUT_RATE * t_total), np.float32)
    for n, dt0 in ((88, 0), (84, 0.22), (88, 0.6), (84, 0.82)):
        s0 = int(dt0 * OUT_RATE)
        t = np.arange(int(1.2 * OUT_RATE)) / OUT_RATE
        env = np.exp(-t / 0.28)
        tone = sum(np.sin(2 * np.pi * _midi(n) * h * t) * (0.18 / (i + 1)) for i, h in enumerate((1, 2.01, 3.02)))
        seg = (tone * env).astype(np.float32)
        out[s0:s0 + len(seg)] += seg[: len(out) - s0]
    return out


def dance_music(seconds: float = 16) -> np.ndarray:
    """120 уд/хв, Am–F–C–G: бочка, клап, хай-хет, бас і арпеджіо."""
    beat = 0.5
    bars = max(1, round(seconds / (4 * beat)))
    n = int((bars * 4 * beat + 0.5) * OUT_RATE)
    out = np.zeros(n, np.float32)
    rng = np.random.default_rng(1)

    def put(start: float, seg: np.ndarray):
        s0 = int(start * OUT_RATE)
        e = min(n, s0 + len(seg))
        out[s0:e] += seg[: e - s0]

    def env(dur: float, attack: float, peak: float, length: int) -> np.ndarray:
        t = np.arange(length) / OUT_RATE
        a = np.clip(t / attack, 0, 1)
        return (a * np.exp(-np.maximum(0, t - attack) / (dur / 4)) * peak).astype(np.float32)

    def kick(t0):
        L = int(0.4 * OUT_RATE)
        t = np.arange(L) / OUT_RATE
        f = 42 + (150 - 42) * np.exp(-t / 0.05)
        ph = 2 * np.pi * np.cumsum(f) / OUT_RATE
        put(t0, np.sin(ph).astype(np.float32) * env(0.3, 0.004, 1.0, L))

    def noise(t0, bright, peak, dur):
        L = int((dur + 0.05) * OUT_RATE)
        w = rng.standard_normal(L).astype(np.float32)
        if bright:
            w = np.diff(w, prepend=0) * 0.6          # «хай-пас»: яскравіше
        put(t0, w * env(dur, 0.002, peak, L))

    def tone(t0, m, kind, peak, dur, harmonics=6):
        L = int((dur + 0.05) * OUT_RATE)
        t = np.arange(L) / OUT_RATE
        f = _midi(m)
        if kind == "saw":
            w = sum(np.sin(2 * np.pi * f * k * t) / k for k in range(1, harmonics + 1)) * 0.6
        else:  # трикутник
            w = sum(((-1) ** ((k - 1) // 2)) * np.sin(2 * np.pi * f * k * t) / (k * k) for k in (1, 3, 5)) * 0.8
        put(t0, w.astype(np.float32) * env(dur, 0.01, peak, L))

    prog = [(45, 69, 72, 76), (41, 69, 72, 77), (48, 67, 72, 76), (43, 67, 71, 74)]
    arp = [0, 1, 2, 1, 0, 2, 1, 2]
    for bar in range(bars):
        root, *ch = prog[bar % 4]
        for b in range(4):
            t = 0.12 + (bar * 4 + b) * beat
            kick(t)
            if b % 2 == 1:
                noise(t, False, 0.45, 0.16)
            noise(t + beat / 2, True, 0.18, 0.04)
            tone(t, root, "saw", 0.32, beat * 0.42, 4)
            tone(t + beat / 2, root + 12, "saw", 0.22, beat * 0.36, 4)
            for k in range(2):
                step = (b * 2 + k) % len(arp)
                nn = ch[arp[step]] + (2 if bar % 2 and b == 3 else 0)
                tone(t + k * beat / 2, nn, "tri", 0.11, beat * 0.4)
    return np.clip(out * 0.22, -1, 1)


# ---------------------------------------------------------------------------
class VoiceAssistant:
    def __init__(self, app):
        self.app = app
        self.ctl = app.ctl
        self.name = app.name
        self.listening = True
        self.wake_word = bool(self.ctl.config().get("wake_word", False))
        # поки ПК не спить, мікрофон чує «Джарвіс…» навіть при згаслому екрані; від батареї — не тримаємо
        self.keep_awake = bool(self.ctl.config().get("keep_awake", True))
        power.set_keep_awake(self.keep_awake)
        self.speaking = False
        self.busy = False
        self.interrupted = False
        self.own = set()
        self.pending: str | None = None
        self.segments: queue.Queue = queue.Queue()
        self.stop_audio = threading.Event()
        self.voice_at = 0.0
        self.spoke_end = 0.0
        self._seg_echo = False
        self.last_activity = time.time()
        self._idle_timer: threading.Timer | None = None
        self._lvl_at = 0.0
        # детектор мовлення (працює в обробнику звуку)
        self._floor = 300.0
        self._in_speech = False
        self._loud = 0
        self._quiet = 0
        self._buf: list[bytes] = []
        self._pre: list[bytes] = []
        self.recognizer = sr.Recognizer() if sr else None
        self.status = "запуск"
        if hasattr(self.ctl, "on_alert"):
            self.ctl.on_alert = self.alert

    # ---------- запуск ----------
    def start(self):
        if not sr:
            print("Голос: бракує пакета SpeechRecognition (pip install SpeechRecognition)", flush=True)
            self.status = "немає розпізнавання"
            return False
        threading.Thread(target=self._stt_loop, daemon=True).start()
        threading.Thread(target=self._mic_loop, daemon=True).start()
        return True

    def _mic_loop(self):
        """Мікрофон з охоронцем: після сну ПК потік звуку часто «замовкає» без жодної помилки —
        тоді за 3 с перечитуємо пристрої й відкриваємо мікрофон заново."""
        fresh = False
        while True:
            try:
                if fresh:                         # перечитати пристрої (після сну / перепідключення)
                    try:
                        sd._terminate()
                        sd._initialize()
                    except Exception:
                        pass
                self._last_cb = time.time()
                with sd.InputStream(samplerate=MIC_RATE, channels=1, dtype="int16", blocksize=BLOCK,
                                    callback=self._on_audio):
                    self.status = "слухаю"
                    print("Голос: мікрофон увімкнено", flush=True)
                    while True:
                        time.sleep(1)
                        if time.time() - self._last_cb > 3:
                            raise RuntimeError("потік звуку замовк (ПК спав?)")
            except Exception as e:      # мікрофон відʼєднали / зайнятий / замовк — пробуємо знову
                self.status = f"мікрофон недоступний: {e}"
                print("Голос:", self.status, "— перезапускаю мікрофон", flush=True)
                fresh = True
                time.sleep(2)

    def _asleep(self) -> bool:
        """Екран згашено («приспи компʼютер» чи сам Windows) — Джарвіс дрімає й чекає, поки покличуть."""
        return power.display_state == 0

    # ---------- детектор мовлення ----------
    def _on_audio(self, indata, frames, t, status):
        self._last_cb = time.time()
        x = indata[:, 0].astype(np.float32)
        rms = float(np.sqrt(np.mean(x * x)) + 1e-6)
        start_thr = max(self._floor * 3.0, 350.0)
        stop_thr = max(self._floor * 2.0, 220.0)
        chunk = indata.tobytes()
        if not self.listening:
            return
        if rms > start_thr:
            self.voice_at = time.time()
        if not self._in_speech:
            if not self.speaking:            # під час промови шум — це сам Джарвіс, поріг не підлаштовуємо
                self._floor = 0.995 * self._floor + 0.005 * min(rms, 4000)
            self._pre = (self._pre + [chunk])[-10:]
            self._loud = self._loud + 1 if rms > start_thr else 0
            if self._loud >= 3:
                self._in_speech = True
                self._buf = list(self._pre)
                self._quiet = 0
                # фраза почалась, поки Джарвіс говорив (чи щойно замовк), — можливо, це його ж голос із колонок
                self._seg_echo = self.speaking or time.time() - self.spoke_end < 0.8
                if not self.busy and not self.speaking and not self._asleep():
                    self.ctl.set_face("listen")
        else:
            self._buf.append(chunk)
            if self.speaking:
                self._seg_echo = True
            self._quiet = self._quiet + 1 if rms < stop_thr else 0
            if not self.busy and not self.speaking and not self._asleep() and time.time() - self._lvl_at > 0.07:
                self._lvl_at = time.time()
                self.ctl.level(min(1.0, rms / 6000))      # «вушка»: рот-колечко реагує на голос
            if self._quiet >= 24 or len(self._buf) > 500:  # 0.7 с тиші або 15 с мовлення
                self._in_speech = False
                if len(self._buf) > 15:
                    self.segments.put((b"".join(self._buf), self._seg_echo))
                elif not self.busy and not self.speaking and not self._asleep():
                    self.ctl.set_face("idle")
                self._buf = []

    # ---------- розпізнавання ----------
    def _stt_loop(self):
        while True:
            pcm, maybe_echo = self.segments.get()
            try:
                text = self.recognizer.recognize_google(sr.AudioData(pcm, MIC_RATE, 2), language="uk-UA")
            except sr.UnknownValueError:
                text = ""
            except Exception as e:           # немає інтернету тощо
                print("Розпізнавання недоступне:", e, flush=True)
                text = ""
            text = (text or "").strip()
            if not text:
                if not self.busy and not self.speaking and not self._asleep():
                    self.ctl.set_face("idle")
                continue
            if maybe_echo and not self.speaking and self.is_echo(text):
                print(f"Відлуння (моя ж фраза), пропускаю: {text}", flush=True)
                continue
            print(f"Почув: {text}", flush=True)
            self.heard(text)

    def is_echo(self, text: str) -> bool:
        w = words(text)
        return not w or sum(x in self.own for x in w) / len(w) >= 0.5

    def wants_barge_in(self, text: str) -> bool:
        fresh = [x for x in words(text) if x not in self.own]
        if any(STOP_RE.match(x) or NAME_RE.match(x) for x in fresh):
            return True
        return not self.is_echo(text) and len(fresh) >= 2 and time.time() - self.voice_at < 2

    def heard(self, text: str):
        if self.speaking:
            if self.wants_barge_in(text):
                w = text.split()
                while len(w) > 1 and words(w[0]) and words(w[0])[0] in self.own:
                    w.pop(0)
                rest = " ".join(w)
                if not all(STOP_RE.match(x) for x in words(rest)):
                    self.pending = rest
                self.interrupt()
            return
        if self.busy:
            if not self.is_echo(text):
                self.pending = text
            return
        threading.Thread(target=self.handle_text, args=(text,), daemon=True).start()

    def interrupt(self):
        self.interrupted = True
        self.stop_audio.set()
        try:
            sd.stop()
        except Exception:
            pass

    # ---------- команда → відповідь ----------
    def handle_text(self, text: str):
        if self.wake_word:
            low = text.lower()
            m = re.search(r"(^|[ ,.!?])(джарв|джерв|жарв|jarvis|кубик)\S*", low)
            if not m:
                self.ctl.set_face("idle")
                return
        if self._asleep():
            # екран згашено: Джарвіс дрімає й прокидається лише на імʼя чи «прокинься» — не на телевізор чи розмову
            if not WAKE_RE.search(text.lower()):
                print(f"Дрімаю, чекаю на імʼя (почув: {text})", flush=True)
                return
            power.wake_display()
        self.busy = True
        self.last_activity = time.time()
        self.ctl.set_face("think")
        try:
            r = self.app.command(text)
        except Exception as e:
            print("Мозок:", repr(e), flush=True)
            r = None
        if r is None:
            self.busy = False
            self.ctl.set_face("confused")
            return
        self.reply(r.text, r.mood, r.after, r.actions)

    def reply(self, text: str, mood: str = "idle", after: str = "", actions=()):
        self.busy = True
        self.interrupted = False
        if self._idle_timer:
            self._idle_timer.cancel()
        try:
            if "stop" in (actions or ()):
                sd.stop()
            self.say(text, mood)
            if not self.interrupted and after == "dance":
                self.dance(16)
                mood = "happy"
            elif not self.interrupted and after == "emotions":
                for m in EMO_SHOW:
                    if self.interrupted:
                        break
                    self.ctl.set_face(m)
                    time.sleep(1.7)
                mood = "happy"
            elif not self.interrupted and after:
                self.ctl.show_screen(after)
            if self.interrupted:
                self.ctl.set_face("listen")
            elif after not in ("card", "night", "screen_off", "pc_sleep", "weather", "forecast"):
                self.ctl.set_face(mood if mood in MOOD_HOLD or mood in ("sleep",) else "idle")
                hold = MOOD_HOLD.get(mood)
                if hold:
                    self._idle_timer = threading.Timer(hold, self._back_to_idle, args=(mood,))
                    self._idle_timer.daemon = True
                    self._idle_timer.start()
        finally:
            self.busy = False
            self.last_activity = time.time()
        nxt, self.pending = self.pending, None
        if nxt and not self.is_echo(nxt):
            self.handle_text(nxt)

    def _back_to_idle(self, mood):
        if not self.busy and not self.speaking and self.ctl.face_desired == mood:
            self.ctl.set_face("idle")

    # ---------- голос ----------
    def say(self, text: str, mood: str = ""):
        text = (text or "").strip()
        if not text:
            return
        self.own = set(words(text))
        self.speaking = True
        self.stop_audio.clear()
        print(f"Джарвіс: {text}", flush=True)
        self.ctl.set_face("talk", mood if mood not in ("idle", "talk") else "")
        try:
            voice = tts.default_voice()
            if voice.startswith("el:") and tts.el_ready():
                try:
                    self._say_eleven(text, voice[3:])
                    return
                except Exception as e:
                    if tts.el_ready():
                        print("ElevenLabs недоступний:", e, flush=True)
            self._say_edge(text)
        finally:
            self.speaking = False
            self.spoke_end = time.time()
            self.ctl.level(0)

    def _eleven_stream(self, text: str, vid: str):
        body = {"text": text, "model_id": tts.EL_MODEL,
                "voice_settings": {"stability": 0.32, "similarity_boost": 0.8, "style": 0.45, "use_speaker_boost": True,
                                   "speed": round(max(0.7, min(1.2, 1 + tts.DEFAULT_RATE / 100)), 2)}}
        req = urllib.request.Request(
            f"https://api.elevenlabs.io/v1/text-to-speech/{vid}/stream?output_format=pcm_22050",
            data=json.dumps(body).encode(), method="POST",
            headers={"xi-api-key": tts.EL_KEY, "Content-Type": "application/json"})
        return urllib.request.urlopen(req, timeout=30)

    def _say_eleven(self, text: str, vid: str):
        try:
            resp = self._eleven_stream(text, vid)
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")
            if "quota_exceeded" in detail:
                tts.el_quota_out(detail)
                raise RuntimeError("скінчились кредити ElevenLabs")
            if e.code == 402 and "paid_plan_required" in detail:
                tts._mark_paid_only(vid)
                fb = tts._premade_fallback()
                if not fb or fb == vid:
                    raise
                resp = self._eleven_stream(text, fb)
            else:
                raise RuntimeError(f"ElevenLabs {e.code}: {detail[:150]}")
        sub = int(OUT_RATE * 0.04) * 2          # 40 мс — крок оновлення рота
        rest = b""
        with resp, sd.RawOutputStream(samplerate=OUT_RATE, channels=1, dtype="int16", latency="low") as out:
            while not self.stop_audio.is_set():
                chunk = resp.read(4410)
                if not chunk:
                    break
                data = rest + chunk
                n = len(data) - len(data) % sub
                rest = data[n:]
                for i in range(0, n, sub):
                    if self.stop_audio.is_set():
                        break
                    piece = data[i:i + sub]
                    out.write(piece)
                    x = np.frombuffer(piece, np.int16).astype(np.float32) / 32768
                    lvl = float(np.sqrt(np.mean(x * x)))
                    self.ctl.level(max(0.0, min(1.0, (lvl - 0.012) * 7)))
            if rest and not self.stop_audio.is_set():
                out.write(rest[: len(rest) - len(rest) % 2])

    def _say_edge(self, text: str):
        """Запасний голос (Microsoft, mp3) — програємо засобами Windows; рот тоді «говорить» сам."""
        if not tts.EDGE:
            time.sleep(min(6, 0.07 * len(text)))
            return
        job = tts.start(text, "uk-UA-OstapNeural")
        job.done.wait(20)
        data = b"".join(job.chunks)
        if not data:
            return
        marks = list(job.words)                  # коли яке слово звучить (мс) — за цим рухається рот
        path = os.path.join(tempfile.gettempdir(), f"jarvis_{os.getpid()}.mp3")
        with open(path, "wb") as f:
            f.write(data)
        import ctypes
        mci = ctypes.windll.winmm.mciSendStringW
        mci("close jv", None, 0, 0)
        mci(f'open "{path}" type mpegvideo alias jv', None, 0, 0)
        mci("play jv", None, 0, 0)
        buf = ctypes.create_unicode_buffer(64)
        t0 = time.time()
        target, next_at, lvl = 0.0, 0.0, 0.0
        import random
        while not self.stop_audio.is_set() and time.time() - t0 < 60:
            mci("status jv mode", buf, 64, 0)
            if buf.value != "playing":
                break
            ms = (time.time() - t0) * 1000
            in_word = any(m["o"] <= ms <= m["o"] + m["d"] for m in marks) if marks else True
            if time.time() >= next_at:               # «склади»: рот відкривається на різну висоту
                target = (0.25 + 0.75 * random.random()) if in_word else 0.03
                next_at = time.time() + 0.07 + 0.06 * random.random()
            lvl += (target - lvl) * 0.5
            self.ctl.level(lvl)
            time.sleep(0.04)
        mci("stop jv", None, 0, 0)
        mci("close jv", None, 0, 0)

    def dance(self, seconds: float = 16):
        self.ctl.set_face("dance")
        music = dance_music(seconds)
        self.stop_audio.clear()
        sd.play(music, OUT_RATE)
        t0 = time.time()
        while time.time() - t0 < len(music) / OUT_RATE and not self.stop_audio.is_set():
            time.sleep(0.1)
        sd.stop()

    # ---------- таймери ----------
    def alert(self, item):
        while self.busy or self.speaking:
            time.sleep(0.3)
        power.wake_display()                 # дзвонить — екран теж прокидається
        try:
            sd.play(chime(), OUT_RATE)
            sd.wait()
            self.reply(item.text, "alarm")
            sd.play(chime(), OUT_RATE)
            sd.wait()
        finally:
            time.sleep(3)
            try:
                self.ctl.timers.ack()
            except Exception:
                pass

    # ---------- перемикачі (для іконки в треї) ----------
    def set_listening(self, on: bool):
        self.listening = on
        if not on:
            self._in_speech = False
            self._buf = []
        self.ctl.set_face("idle" if on else "sleep")

    def set_keep_awake(self, on: bool):
        self.keep_awake = on
        power.set_keep_awake(on)
        if hasattr(self.ctl, "settings"):
            self.ctl.settings["keep_awake"] = on
            try:
                self.ctl._save()
            except Exception:
                pass

    def set_wake_word(self, on: bool):
        self.wake_word = on
        if hasattr(self.ctl, "settings"):
            self.ctl.settings["wake_word"] = on
            try:
                self.ctl._save()
            except Exception:
                pass
