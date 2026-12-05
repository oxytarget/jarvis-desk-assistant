"""Іконка Джарвіса в треї: слухати / не слухати, «лише коли кличу на імʼя», сторінка, вихід."""
from __future__ import annotations

import os
import threading
import webbrowser

from PIL import Image, ImageDraw

try:
    import pystray
except ImportError:          # pip install pystray
    pystray = None


def icon_image(listening: bool = True) -> Image.Image:
    im = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([2, 2, 62, 62], radius=16, fill=(8, 10, 14, 255))
    c = (255, 255, 255, 255) if listening else (120, 120, 120, 255)
    d.rounded_rectangle([15, 16, 27, 36], radius=6, fill=c)
    d.rounded_rectangle([37, 16, 49, 36], radius=6, fill=c)
    d.arc([20, 30, 44, 50], start=30, end=150, fill=c, width=4)
    return im


def run(voice, url: str):
    """Блокує потік (викликати у фоні). Повертає False, якщо pystray не встановлено."""
    if pystray is None:
        print("Трей: бракує пакета pystray (pip install pystray)", flush=True)
        return False

    def toggle_listen(icon, item):
        voice.set_listening(not voice.listening)
        icon.icon = icon_image(voice.listening)

    def toggle_wake(icon, item):
        voice.set_wake_word(not voice.wake_word)

    def toggle_awake(icon, item):
        voice.set_keep_awake(not voice.keep_awake)

    def open_page(icon, item):
        webbrowser.open(url)

    def quit_(icon, item):
        icon.stop()
        os._exit(0)

    menu = pystray.Menu(
        pystray.MenuItem("Слухаю", toggle_listen, checked=lambda i: voice.listening, default=True),
        pystray.MenuItem("Лише коли кличу на імʼя", toggle_wake, checked=lambda i: voice.wake_word),
        pystray.MenuItem("Не давати компʼютеру засинати (від мережі)", toggle_awake, checked=lambda i: voice.keep_awake),
        pystray.MenuItem("Сторінка (налаштування)", open_page),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Вийти", quit_),
    )
    icon = pystray.Icon("jarvis", icon_image(True), "Джарвіс", menu)
    icon.run()
    return True


def start(voice, url: str):
    threading.Thread(target=run, args=(voice, url), daemon=True).start()
