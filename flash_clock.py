"""Залити прошивку на годинник по Wi-Fi.

  python flash_clock.py                      — зібрана прошивка Джарвіса (firmware/.pio/build/clock/firmware.bin)
  python flash_clock.py SDP_V1.1.8_….bin     — будь-який .bin, зокрема заводський (повернути як було)
  --ip 192.168.1.232                         — адреса годинника (типово ця)

Сам визначає, що зараз на годиннику:
  заводська прошивка → POST /update_ota (поле «update», імʼя файла мусить починатися з «SDP»);
  прошивка Джарвіса  → POST /update (стандартний оновлювач ESP8266).
Після заливки чекає, поки годинник перезавантажиться й знову зʼявиться в мережі.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
def _default_bin() -> str:
    """firmware.bin після `pio run`: у firmware/.pio або в build_dir із firmware/local*.ini."""
    import configparser
    import glob
    cp = configparser.ConfigParser()
    cp.read(sorted(glob.glob(os.path.join(HERE, "firmware", "local*.ini"))), encoding="utf-8")
    build = cp.get("platformio", "build_dir", fallback=os.path.join(HERE, "firmware", ".pio", "build"))
    return os.path.join(build, "clock", "firmware.bin")


DEFAULT_BIN = _default_bin()
SKETCH_MAX = 1_028_096          # 1 МБ під програму (розмітка 4M3M), як у заводській


def get(url: str, timeout=6) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""
    except OSError:
        return 0, b""


def detect(ip: str) -> tuple[str, str]:
    code, body = get(f"http://{ip}/info")
    if code == 200 and body.startswith(b"{"):
        try:
            return "jarvis", json.loads(body).get("version", "?")
        except ValueError:
            pass
    code, body = get(f"http://{ip}/version")
    if code == 200:
        return "stock", body.decode("utf-8", "replace").strip()
    return "", ""


def post_file(url: str, field: str, filename: str, data: bytes, timeout=180) -> tuple[int, str]:
    boundary = uuid.uuid4().hex
    head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"{filename}\"\r\n"
            f"Content-Type: application/octet-stream\r\n\r\n").encode()
    body = head + data + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")[:300]
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:300]
    except OSError as e:          # годинник міг перезавантажитись, не дочекавшись кінця відповіді — це нормально
        return -1, str(e)


SETTINGS = os.path.join(HERE, "clock_settings.json")
KEEP = ("weatherkey", "city", "celsius", "hour12", "mile", "timeformat", "brightness", "nightmode", "starttime",
        "stoptime", "nightbrightness", "color1", "color2", "color3", "ntp", "zone")


def save_settings(ip: str):
    """Перед заміною заводської прошивки зберігаємо на ПК те, що Джарвіс брав із годинника (ключ погоди, місто…).
    Wi-Fi-пароль і назву мережі НЕ зберігаємо — вони лишаються лише на самому годиннику."""
    code, body = get(f"http://{ip}/config")
    if code != 200:
        sys.exit("Не вдалося прочитати налаштування годинника — без них зламається погода. Прошивку не заливаю.")
    cfg = json.loads(body)
    keep = {k: cfg[k] for k in KEEP if k in cfg}
    old = {}
    if os.path.exists(SETTINGS):
        old = json.load(open(SETTINGS, encoding="utf-8"))
    old.update(keep)
    with open(SETTINGS, "w", encoding="utf-8") as f:
        json.dump(old, f, ensure_ascii=False, indent=1)
    print(f"Збережено налаштування годинника в {os.path.basename(SETTINGS)}: {', '.join(sorted(keep))}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("bin", nargs="?", default=DEFAULT_BIN)
    ap.add_argument("--ip", default="192.168.1.232")
    a = ap.parse_args()

    data = open(a.bin, "rb").read()
    if not data or data[0] != 0xE9:
        sys.exit("Це не схоже на прошивку ESP8266 (перший байт має бути 0xE9).")
    if len(data) > SKETCH_MAX // 2 + 60_000:
        print(f"Увага: прошивка {len(data) // 1024} КБ — може не вміститись для оновлення по Wi-Fi.")

    kind, ver = detect(a.ip)
    if not kind:
        sys.exit(f"Годинник {a.ip} не відповідає. Увімкни його й перевір, що він у тій самій мережі.")
    print(f"На годиннику зараз: {ver} ({'заводська' if kind == 'stock' else 'Джарвіс'}); "
          f"заливаю {os.path.basename(a.bin)} — {len(data) // 1024} КБ…")

    if kind == "stock":
        save_settings(a.ip)
    t0 = time.time()
    if kind == "stock":
        code, text = post_file(f"http://{a.ip}/update_ota", "update", "SDP_jarvis.bin", data)
    else:
        code, text = post_file(f"http://{a.ip}/update", "firmware", os.path.basename(a.bin), data)
    print(f"Відповідь ({time.time() - t0:.0f} с): {code} {text.strip()[:120]}")
    if code not in (200, -1):
        sys.exit("Годинник не прийняв прошивку — на ньому лишилась попередня, нічого не зламано.")

    print("Чекаю, поки годинник перезавантажиться…")
    time.sleep(8)
    for _ in range(45):
        kind2, ver2 = detect(a.ip)
        if kind2:
            print(f"Готово: тепер на годиннику {ver2}.")
            if kind2 == "jarvis":
                print(get(f"http://{a.ip}/info")[1].decode())
            return
        time.sleep(2)
    print("Годинник не повернувся за 90 с за старою адресою. Можливо, він отримав іншу IP або підняв точку "
          "доступу «Jarvis-Clock» (тоді: підключись до неї й відкрий http://192.168.4.1).")


if __name__ == "__main__":
    main()
