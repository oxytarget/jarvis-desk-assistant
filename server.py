"""Кубик — ШІ-аватар для годинника SD PRO.

    python server.py                      # годинник 192.168.1.232, сторінка http://127.0.0.1:8790
    python server.py --device 192.168.1.50
    python server.py --restore            # лише повернути годинник до звичайного режиму

Сторінку відкривати в Microsoft Edge або Chrome (потрібні розпізнавання мови і синтез голосу).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEY_VARS = ("OPENROUTER_API_KEY", "OPENROUTER_MODEL", "ANTHROPIC_API_KEY",
            "ELEVENLABS_API_KEY", "ELEVENLABS_VOICE_ID", "ELEVENLABS_MODEL")


def _load_user_env():
    """Ключі, задані через `setx`, видно лише новим вікнам. Дочитуємо їх із реєстру (HKCU\\Environment),
    щоб вистачало просто перезапустити Кубика."""
    if os.name != "nt":
        return
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            for name in KEY_VARS:
                if not os.environ.get(name):
                    try:
                        os.environ[name] = str(winreg.QueryValueEx(k, name)[0])
                    except FileNotFoundError:
                        pass
    except OSError:
        pass


_load_user_env()   # до імпорту tts / ai — вони читають ключі при завантаженні

import markets  # noqa: E402
import pc  # noqa: E402
import power  # noqa: E402
import tts  # noqa: E402
from assistant import FACE_STATES, Controller, Reply, RuleBrain  # noqa: E402
from device import DeviceError  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")


class App:
    def __init__(self, args):
        self.args = args
        self.name = args.name
        import fwclock
        self.firmware = fwclock.detect(args.device, wait=20) == "jarvis"
        if self.firmware:                       # прошивка Джарвіса: обличчя малює сам годинник
            self.ctl = fwclock.FwController(args.device, hold_seconds=args.hold)
        else:                                   # заводська прошивка: обличчя — GIF-слайдшоу
            self.ctl = Controller(args.device, hold_seconds=args.hold)
        self.rules = RuleBrain(self.ctl, args.name)
        self.ai = None
        self.ai_reason = ""
        self.cmd_lock = threading.Lock()
        self.last_poll = 0.0
        import ai as ai_mod
        if args.rules:
            self.ai_reason = "вимкнено параметром --rules"
        elif ai_mod.openrouter_key():                       # OpenRouter — пріоритетно, якщо є ключ
            self.ai = ai_mod.OpenRouterBrain(self.ctl, args.name)
        elif ai_mod.credentials_present():
            try:
                self.ai = ai_mod.ClaudeBrain(self.ctl, args.name)
            except ImportError:
                self.ai_reason = "не встановлено пакет anthropic (pip install anthropic)"
        else:
            self.ai_reason = "не задано OPENROUTER_API_KEY (або ANTHROPIC_API_KEY)"
        self.mode = "ai" if self.ai else "rules"

    # ---- запуск режиму аватара у фоні ----
    def connect_loop(self):
        if self.firmware:
            return self._fw_loop()
        while True:
            if not self.ctl.avatar_mode:
                if self.ctl.ping():
                    try:
                        self.ctl.enter_avatar_mode()
                    except DeviceError as e:
                        print("Не вдалося увімкнути режим аватара:", e, flush=True)
                elif not self.args.quiet:
                    print(f"Годинник {self.args.device} недоступний, пробую ще…", flush=True)
            elif time.time() - self.ctl.last_ok > 20:
                self.ctl.ping()
            time.sleep(10)

    def _fw_loop(self):
        """Прошивка Джарвіса: «я тут» щопівхвилини; годинник перезавантажився — повертаємо обличчя й яскравість."""
        c = self.ctl
        last_uptime = None
        while True:
            try:
                info = c.dev.info()
                c._ok()
                c.version = info.get("version", "")
                up = info.get("uptime", 0)
                if last_uptime is None or up < last_uptime:
                    c.enter_avatar_mode()
                last_uptime = up
            except DeviceError:
                if c.online and not self.args.quiet:
                    print(f"Годинник {self.args.device} недоступний, пробую ще…", flush=True)
                c.online = False
                last_uptime = None
            c.dev.send("P")
            c.sync_wake()                        # MAC ПК і найближчий будильник — годинник розбудить ПК, якщо треба
            time.sleep(25)

    def command(self, text: str) -> Reply:
        with self.cmd_lock:
            # «відкрий телеграм», «пауза», «гучніше», «так» на «точно вимкнути?» — одразу, без ШІ (миттєво)
            try:
                r = self.rules.pc_fast(text)
            except Exception as e:
                print("Керування ПК:", repr(e), flush=True)
                r = None
            if r:
                if self.ai:
                    self.ai.note(text, r.text)     # щоб ШІ знав контекст («а тепер закрий його»)
                return r
            if self.mode == "ai" and self.ai:
                try:
                    return self.ai.handle(text)
                except Exception as e:  # мережа / ліміти / ключ — відповідаємо локально
                    print("ШІ недоступний:", repr(e), flush=True)
                    if self.ai.disabled_reason:
                        self.ai_reason = self.ai.disabled_reason
                        self.mode = "rules"
                    r = self.rules.handle(text)
                    r.source = "rules (ШІ недоступний)"
                    return r
            try:
                return self.rules.handle(text)
            except DeviceError as e:
                return Reply(f"Годинник не відповідає. {e}", "confused")

    def status(self) -> dict:
        c = self.ctl
        return {
            "name": self.name, "device": self.args.device, "online": c.online,
            "version": c.version, "avatar_mode": c.avatar_mode, "screen": c.screen,
            "face": c.face_desired, "mode": self.mode, "ai_available": bool(self.ai),
            "ai_name": self.ai.label if self.ai else "", "ai_reason": self.ai_reason, "log": c.log[-8:],
            **c.timers.view(),                       # таймери з залишком і дзвінки, що зараз «дзвонять»
            "tts": "neural" if tts.AVAILABLE else "browser", "voices": tts.VOICES if tts.EDGE else {},
            "el_voices": [{**v, "paid": v["id"] in tts.PAID_ONLY} for v in tts.el_voices()],
            "default_voice": tts.default_voice(), "default_rate": tts.DEFAULT_RATE,
            "default_pitch": tts.DEFAULT_PITCH, "card": c.last_card or c.last_weather,
            "voice_mode": bool(getattr(self, "voice", None)),     # слухає мікрофон сам — сторінці слухати не треба
        }


def start_tts(text: str, b: dict) -> str | None:
    """Запускає нейронну озвучку у фоні; сторінка одразу бере потік /api/tts/<id>.mp3."""
    if not (tts.AVAILABLE and text and b.get("voice")):
        return None
    try:
        return tts.start(text, b.get("voice"), b.get("rate"), b.get("pitch")).id
    except Exception as e:
        print("Синтез голосу недоступний:", e, flush=True)
        return None


def make_handler(app: App):
    class H(BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):
            pass

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if not n:
                return {}
            try:
                return json.loads(self.rfile.read(n))
            except ValueError:
                return {}

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                with open(os.path.join(WEB, "index.html"), "rb") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            elif self.path == "/api/status":
                app.last_poll = time.time()          # сторінка жива (для «закрий хром» разом зі мною)
                self._json(app.status())
            elif self.path.startswith("/api/tts/"):
                self._tts(self.path[len("/api/tts/"):])
            elif self.path.startswith("/api/icon/") and self.path.endswith(".png"):
                path = markets.icon_file(self.path[len("/api/icon/"):-4])   # лише файли з icons/, імʼя очищене
                if path:
                    with open(path, "rb") as f:
                        self._send(200, f.read(), "image/png")
                else:
                    self._send(404, b"not found", "text/plain")
            else:
                self._send(404, b"not found", "text/plain")

        def _tts(self, name: str):
            job = tts.get(name.split(".")[0])
            if not job:
                return self._send(404, b"no such tts", "text/plain")
            if name.endswith(".json"):           # слова з часом — для субтитрів
                job.done.wait(20)
                return self._json({"words": job.words, "error": job.error})
            # mp3 потоком: браузер починає грати з першого шматка
            with job.cond:
                while not job.chunks and not job.done.is_set():
                    job.cond.wait(timeout=10)
            if not job.chunks:
                return self._send(503, job.error.encode() or b"tts failed", "text/plain; charset=utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                for chunk in job.stream():
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def do_POST(self):
            # захист від чужих сайтів: приймаємо лише запити з нашої сторінки
            origin = self.headers.get("Origin", "")
            if origin and not origin.startswith(("http://localhost:", "http://127.0.0.1:")):
                return self._send(403, b"forbidden", "text/plain")
            b = self._body()
            if self.path == "/api/face":
                st = b.get("state", "")
                if st in FACE_STATES:
                    app.ctl.set_face(st)
                return self._json({"ok": True})
            if self.path == "/api/hear":                # «почути» фразу без мікрофона (для перевірки)
                v = getattr(app, "voice", None)
                if not v:
                    return self._json({"ok": False, "error": "голосовий режим вимкнено"})
                threading.Thread(target=v.heard, args=(str(b.get("text", ""))[:500],), daemon=True).start()
                return self._json({"ok": True})
            if self.path == "/api/command":
                text = str(b.get("text", ""))[:500]
                t0 = time.time()
                r = app.command(text)
                out = {"reply": r.text, "mood": r.mood, "actions": r.actions, "source": r.source,
                       "after": r.after, "screen": app.ctl.screen, **r.data}
                out["tts"] = start_tts(r.text, b)
                print(f"🎤 {text}\n🤖 {r.text}  [{r.source}, {time.time() - t0:.1f} с]", flush=True)
                return self._json(out)
            if self.path == "/api/say":            # озвучити готову фразу (привітання тощо)
                tid = start_tts(str(b.get("text", ""))[:1500], {**b, "voice": b.get("voice") or tts.default_voice()})
                return self._json({"tts": tid}, 200 if tid else 503)
            if self.path == "/api/ack":            # сторінка відтворила дзвінок — вимикаємо
                app.ctl.timers.ack()
                return self._json({"ok": True})
            if self.path == "/api/night":          # те саме, що сон/пробудження ПК (для перевірки)
                threading.Thread(target=app.ctl.night if b.get("on") else app.ctl.wake, daemon=True).start()
                return self._json({"ok": True})
            if self.path == "/api/show":           # показати екран після промови (з анімацією)
                screen = str(b.get("screen", ""))
                if app.ctl.avatar_mode and screen:
                    app.ctl.show_screen_async(screen)
                return self._json({"ok": True})
            if self.path == "/api/avatar":
                try:
                    msg = app.ctl.enter_avatar_mode() if b.get("on") else app.ctl.restore_clock()
                except DeviceError as e:
                    msg = f"Годинник не відповідає: {e}"
                return self._json({"message": msg})
            if self.path == "/api/mode":
                if b.get("mode") == "ai" and app.ai:
                    app.mode = "ai"
                else:
                    app.mode = "rules"
                return self._json(app.status())
            self._send(404, b"not found", "text/plain")

    return H


def open_browser(url: str):
    for p in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if os.path.exists(p):
            subprocess.Popen([p, url])
            return
    webbrowser.open(url)


_instance_lock = None


def single_instance() -> bool:
    """Лише один Джарвіс: два одночасно ділили б мікрофон і годинник."""
    if os.name != "nt":
        return True
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = ctypes.c_void_p
    global _instance_lock
    _instance_lock = k32.CreateMutexW(None, False, r"Local\JarvisKubikAssistant")
    return ctypes.get_last_error() != 183          # ERROR_ALREADY_EXISTS


def main():
    ap = argparse.ArgumentParser(description="Кубик — ШІ-аватар для годинника SD PRO")
    ap.add_argument("--device", default=os.environ.get("KUBIK_DEVICE", "192.168.1.232"))
    ap.add_argument("--port", type=int, default=8790)    # 8765 часто зайнятий іншими програмами
    ap.add_argument("--name", default="Джарвіс")
    ap.add_argument("--hold", type=int, default=0, help="скільки секунд тримати інший екран (0 = поки не скажеш «повернись»)")
    ap.add_argument("--rules", action="store_true", help="не використовувати ШІ, лише локальні команди")
    ap.add_argument("--keep", action="store_true", help="не повертати годинник у звичайний режим при виході")
    ap.add_argument("--restore", action="store_true", help="повернути годинник у звичайний режим і вийти")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--page", action="store_true", help="відкрити сторінку в браузері (з прошивкою Джарвіса вона не потрібна)")
    ap.add_argument("--no-voice", action="store_true", help="не слухати мікрофон напряму (лише сторінка)")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):  # консоль Windows не завжди в UTF-8
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    if args.restore:
        print(Controller(args.device).restore_clock())
        return
    if not single_instance():
        print(f"{args.name} уже запущено — другий примірник не потрібен.", flush=True)
        return

    app = App(args)
    threading.Thread(target=app.connect_loop, daemon=True).start()
    threading.Thread(target=tts.prewarm, daemon=True).start()   # перший синтез повільніший — робимо його заздалегідь
    # ПК засинає / вимикає екран → Кубик засинає й за хвилину гасне; прокинувся → Кубик теж
    if power.start(on_sleep=app.ctl.night, on_wake=app.ctl.wake):
        print(f"Стежу за сном ПК: засне ПК — засне й {args.name}", flush=True)
    srv = None
    for port in range(args.port, args.port + 10):  # порт зайняла інша програма — беремо наступний вільний
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
            break
        except OSError:
            print(f"Порт {port} зайнятий іншою програмою — пробую {port + 1}", flush=True)
    if srv is None:
        print(f"Порти {args.port}–{args.port + 9} зайняті — запустіть із --port <інший>", flush=True)
        sys.exit(1)
    args.port = port
    url = f"http://127.0.0.1:{args.port}/"  # не localhost: на Windows він спершу пробує IPv6 і гальмує
    pc.ui_url, pc.ui_seen = url, (lambda: app.last_poll)
    pc.prewarm()                               # меню Пуск і папки — заздалегідь, щоб «відкрий …» був миттєвим
    markets.prefetch_icons()                   # значки відомих монет — для карток курсу
    print(f"{args.name} слухає на {url}   (годинник: {args.device}, мозок: "
          f"{app.ai.label if app.ai else 'локальні команди — ' + app.ai_reason}, голос: "
          f"{('ElevenLabs' if tts.EL_KEY else 'нейронний Остап') if tts.AVAILABLE else 'браузера (pip install edge-tts)'})")
    # прошивка Джарвіса: слухаємо мікрофон самі, без браузера; іконка — у треї
    voice_on = app.firmware and not args.no_voice
    if voice_on:
        import tray
        import voice
        app.voice = voice.VoiceAssistant(app)
        if app.voice.start():
            print(f"{args.name} слухає мікрофон сам — браузер не потрібен. Іконка в треї: слухати / вийти.", flush=True)
            tray.start(app.voice, url)
            if not args.quiet:
                threading.Thread(target=app.voice.say, args=("Я на звʼязку.", "happy"), daemon=True).start()
        else:
            voice_on = False
            app.voice = None
    print("Ctrl+C — вийти" + ("" if args.keep or app.firmware else " і повернути годинник у звичайний режим"), flush=True)
    if args.page or (not args.no_browser and not voice_on):
        threading.Timer(0.8, open_browser, [url]).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        if not args.keep and app.ctl.avatar_mode and not app.firmware:
            try:
                print(app.ctl.restore_clock())
            except DeviceError as e:
                print("Не вдалося відновити годинник:", e)


if __name__ == "__main__":
    main()
