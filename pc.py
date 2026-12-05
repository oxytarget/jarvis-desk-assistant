"""Керування компʼютером «як Джарвіс»: програми, папки, файли, сайти, музика й гучність, скріншоти, вікна, сон.

Безпека — лише закритий набір дій, жодних довільних команд чи скриптів:
  * програми запускаються тільки з меню Пуск (як клік по ярлику); папки — у Провіднику;
    сайти — лише http/https у браузері за замовчуванням;
  * файли відкриваються лише «безпечних» типів (документи, фото, відео, музика, архіви) — не .exe/.bat/.ps1;
  * «закрий» — звичайне закриття вікна (програма сама спитає про незбережене), примусово — лише на пряме
    прохання; вікна самого Кубика й системні процеси не чіпаються;
  * сон, вимкнення й перезавантаження — тільки після «так»; вимкнення з затримкою й можливістю скасувати.
Програми запускаються через Провідник (shell:AppsFolder), тож живуть незалежно від Кубика.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import datetime as dt
import difflib
import json
import os
import random
import re
import subprocess
import threading
import time
import urllib.parse
import uuid

WIN = os.name == "nt"
NO_WINDOW = 0x08000000
DEVNULL = subprocess.DEVNULL


class PCError(Exception):
    """Дію не виконано — текст можна сказати вголос."""


class PCNotFound(PCError):
    """Не зрозумів, що саме відкрити/закрити (у швидкому режимі віддаємо фразу ШІ)."""


# ---------------------------------------------------------------------------
# WinAPI (власні екземпляри бібліотек — щоб argtypes не впливали на інші модулі)
# ---------------------------------------------------------------------------
class GUID(ctypes.Structure):
    _fields_ = [("a", wt.DWORD), ("b", wt.WORD), ("c", wt.WORD), ("d", ctypes.c_ubyte * 8)]

    @classmethod
    def of(cls, s: str) -> "GUID":
        return cls.from_buffer_copy(uuid.UUID(s).bytes_le)


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUTU(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _INPUTU)]


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", wt.DWORD), ("dwMemoryLoad", wt.DWORD)] + [
        (n, ctypes.c_ulonglong) for n in ("total", "avail", "tpage", "apage", "tvirt", "avirt", "aext")]


class POWERSTATUS(ctypes.Structure):
    _fields_ = [("ac", wt.BYTE), ("flag", wt.BYTE), ("pct", wt.BYTE), ("saver", wt.BYTE),
                ("left", wt.DWORD), ("full", wt.DWORD)]


class SHELLEXECUTEINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("fMask", wt.ULONG), ("hwnd", wt.HWND), ("lpVerb", wt.LPCWSTR),
                ("lpFile", wt.LPCWSTR), ("lpParameters", wt.LPCWSTR), ("lpDirectory", wt.LPCWSTR),
                ("nShow", ctypes.c_int), ("hInstApp", wt.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                ("lpClass", wt.LPCWSTR), ("hkeyClass", wt.HKEY), ("dwHotKey", wt.DWORD), ("hIcon", wt.HANDLE),
                ("hProcess", wt.HANDLE)]


class LUID(ctypes.Structure):
    _fields_ = [("lo", wt.DWORD), ("hi", wt.LONG)]


class TOKEN_PRIVILEGES(ctypes.Structure):
    _fields_ = [("count", wt.DWORD), ("luid", LUID), ("attrs", wt.DWORD)]


if WIN:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    ole32 = ctypes.WinDLL("ole32")
    advapi32 = ctypes.WinDLL("advapi32")
    try:
        dwmapi = ctypes.WinDLL("dwmapi")
        dwmapi.DwmGetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
    except OSError:
        dwmapi = None
    WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    user32.EnumWindows.argtypes = [WNDENUMPROC, wt.LPARAM]
    user32.IsWindowVisible.argtypes = [wt.HWND]
    user32.GetWindow.argtypes = [wt.HWND, wt.UINT]
    user32.GetWindow.restype = wt.HWND
    user32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
    user32.GetWindowTextLengthW.argtypes = [wt.HWND]
    user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.GetForegroundWindow.restype = wt.HWND
    user32.keybd_event.argtypes = [wt.BYTE, wt.BYTE, wt.DWORD, ctypes.c_size_t]
    user32.SendInput.argtypes = [wt.UINT, ctypes.c_void_p, ctypes.c_int]
    kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel32.OpenProcess.restype = wt.HANDLE
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    kernel32.GetCurrentProcess.restype = wt.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    kernel32.K32EnumProcesses.argtypes = [ctypes.POINTER(wt.DWORD), wt.DWORD, ctypes.POINTER(wt.DWORD)]
    kernel32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(MEMORYSTATUSEX)]
    kernel32.GetSystemPowerStatus.argtypes = [ctypes.POINTER(POWERSTATUS)]
    kernel32.GetSystemTimes.argtypes = [ctypes.POINTER(ctypes.c_ulonglong)] * 3
    shell32.SHGetKnownFolderPath.argtypes = [ctypes.POINTER(GUID), wt.DWORD, wt.HANDLE,
                                             ctypes.POINTER(ctypes.c_wchar_p)]
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFO)]
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wt.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoCreateInstance.argtypes = [ctypes.POINTER(GUID), ctypes.c_void_p, wt.DWORD, ctypes.POINTER(GUID),
                                       ctypes.POINTER(ctypes.c_void_p)]
    ole32.CoCreateInstance.restype = ctypes.c_long
    advapi32.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
    advapi32.LookupPrivilegeValueW.argtypes = [wt.LPCWSTR, wt.LPCWSTR, ctypes.POINTER(LUID)]
    advapi32.AdjustTokenPrivileges.argtypes = [wt.HANDLE, wt.BOOL, ctypes.POINTER(TOKEN_PRIVILEGES), wt.DWORD,
                                               ctypes.c_void_p, ctypes.c_void_p]

FOLDERS = {   # FOLDERID_* — справжні шляхи (у тебе частина з них в OneDrive)
    "desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
    "downloads": "374DE290-123F-4565-9164-39C4925E467B", "pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
    "music": "4BD8D571-6D19-48D3-BE97-422220080E43", "videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFC",
    "screenshots": "B7BEDE81-DF94-4682-A7D8-57A52620B86F",
}


def known_folder(name: str) -> str | None:
    p = ctypes.c_wchar_p()
    if shell32.SHGetKnownFolderPath(ctypes.byref(GUID.of(FOLDERS[name])), 0, None, ctypes.byref(p)) != 0:
        return None
    try:
        return p.value
    finally:
        ole32.CoTaskMemFree(ctypes.cast(p, ctypes.c_void_p))


def _exe(pid: int) -> str:
    h = kernel32.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf, n = ctypes.create_unicode_buffer(1024), wt.DWORD(1024)
        return buf.value if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) else ""
    finally:
        kernel32.CloseHandle(h)


def _running() -> set[str]:
    arr, got = (wt.DWORD * 4096)(), wt.DWORD()
    kernel32.K32EnumProcesses(arr, ctypes.sizeof(arr), ctypes.byref(got))
    return {p.lower() for p in (_exe(pid) for pid in arr[: got.value // 4]) if p}


SKIP_CLASSES = {"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW"}


def _windows() -> list[dict]:
    """Звичайні видимі вікна верхнього рівня (як на панелі завдань)."""
    out = []

    def cb(hwnd, _):
        try:
            if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, 4):     # GW_OWNER — спливаючі
                return True
            if user32.GetWindowLongW(hwnd, -20) & 0x80:                           # WS_EX_TOOLWINDOW
                return True
            if dwmapi:
                cloaked = ctypes.c_int(0)
                dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4)  # інший стіл / приховане
                if cloaked.value:
                    return True
            n = user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            title, cls = ctypes.create_unicode_buffer(n + 1), ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, title, n + 1)
            user32.GetClassNameW(hwnd, cls, 256)
            if cls.value in SKIP_CLASSES:
                return True
            pid = wt.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            path = _exe(pid.value)
            out.append({"hwnd": hwnd, "title": title.value, "cls": cls.value, "pid": pid.value, "path": path,
                        "exe": os.path.splitext(os.path.basename(path))[0].lower()})
        except Exception:
            pass
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return out


def _pct(n) -> str:
    n = int(round(float(n)))
    word = "відсоток" if n % 10 == 1 and n % 100 != 11 else         "відсотки" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else "відсотків"
    return f"{n} {word}"


# Сторінка Кубика відкрита в браузері. Якщо «закрий хром» прибрав і її — відкриємо знову (сервер це задає).
ui_url = ""
ui_seen = lambda: 0.0                  # noqa: E731 — коли сторінка востаннє питала статус (задає сервер)
BROWSERS = {"chrome", "msedge", "opera", "firefox", "brave", "vivaldi"}
_reopen_pending = False


def _close(w: dict):
    """WM_CLOSE — як натиснути хрестик (програма сама спитає про незбережене)."""
    global _reopen_pending
    alive = time.time() - ui_seen() < 3               # сторінка Кубика зараз працює
    user32.PostMessageW(w["hwnd"], 0x0010, 0, 0)
    if w["exe"] in BROWSERS and ui_url and alive and not _reopen_pending:
        _reopen_pending = True

        def check():
            global _reopen_pending
            time.sleep(5)
            _reopen_pending = False
            if time.time() - ui_seen() > 4:
                print("Сторінку Кубика закрили разом із браузером — відкриваю знову", flush=True)
                _open(ui_url)
        threading.Thread(target=check, daemon=True).start()


def _key(vk: int, times: int = 1):
    for _ in range(times):
        user32.keybd_event(vk, 0, 1, 0)          # KEYEVENTF_EXTENDEDKEY
        user32.keybd_event(vk, 0, 1 | 2, 0)      # + KEYUP


def _combo(*vks: int):
    for vk in vks:
        user32.keybd_event(vk, 0, 0, 0)
    for vk in reversed(vks):
        user32.keybd_event(vk, 0, 2, 0)


def _explorer(arg: str):
    """Ярлик меню Пуск (shell:AppsFolder\\…) чи папка — через Провідник. Процес — не наш, Кубик його не тримає.
    Адреси й файли сюди НЕ передавати: адресу з «?…» Провідник не розуміє й відкриває замість неї папку."""
    subprocess.Popen(["explorer.exe", arg], stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL, creationflags=NO_WINDOW)


def _open(target: str):
    """Адреса (https://, steam://) чи файл — програмою за замовчуванням, як подвійний клік (ShellExecuteEx).
    SEE_MASK_NOASYNC обовʼязковий: без нього Windows передає адресу браузеру асинхронно, і якщо потік
    завершився раніше — вкладка просто не відкривається."""
    def run():
        hr = ole32.CoInitializeEx(None, 0x2 | 0x4)       # однопотоковий + без OLE1 DDE, як радить MSDN
        try:
            e = SHELLEXECUTEINFO(cbSize=ctypes.sizeof(SHELLEXECUTEINFO), fMask=0x100 | 0x400,  # NOASYNC | NO_UI
                                 lpVerb="open", lpFile=target, nShow=1)
            if not shell32.ShellExecuteExW(ctypes.byref(e)):
                print(f"Не вдалося відкрити {target[:80]} (помилка {ctypes.get_last_error()})", flush=True)
        finally:
            if hr in (0, 1):
                ole32.CoUninitialize()
    threading.Thread(target=run, daemon=True).start()


# ---------------------------------------------------------------------------
# Нечітке порівняння назв: «фотошоп» ≈ «Adobe Photoshop 2022», «дискорд» ≈ «Discord»
# ---------------------------------------------------------------------------
_UA = dict(zip("абвгґдеєжзиіїйклмнопрстуфхцчшщьюяыэёъ",
               ["a", "b", "v", "g", "g", "d", "e", "e", "zh", "z", "i", "i", "i", "i", "k", "l", "m", "n", "o", "p",
                "r", "s", "t", "u", "f", "h", "ts", "ch", "sh", "sh", "", "yu", "ya", "i", "e", "e", ""]))


def key(s: str, strip_versions: bool = False) -> str:
    s = s.lower().replace("&", " and ").replace("’", "").replace("'", "").replace("ʼ", "")
    if strip_versions:
        s = re.sub(r"\((?:r|tm|64[- ]?bit|x64|x86)\)|\b(?:x64|x86|64[- ]?bit|(?:19|20)\d\d)\b|[®™©]", " ", s)
    s = "".join(_UA.get(ch, ch) for ch in s)
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    for a, b in (("ph", "f"), ("ck", "k"), ("qu", "kv"), ("x", "ks"), ("w", "v"), ("ea", "i"), ("ee", "i"),
                 ("oo", "u"), ("j", "dzh"), ("y", "i"), ("c", "k"), ("kh", "h")):
        s = s.replace(a, b)
    s = re.sub(r"([a-z])\1+", r"\1", s)
    return " ".join(s.split())


def _ratio(sm: difflib.SequenceMatcher, a: str, floor: float) -> float:
    sm.set_seq1(a)
    if sm.real_quick_ratio() < floor or sm.quick_ratio() < floor:   # дешеві верхні межі — відсікаємо одразу
        return 0.0
    return sm.ratio()


def score(q: str, name: str, floor: float = 0.0) -> float:
    """q і name — уже через key(). 1.0 — збіг; частковий збіг словами трохи нижче за повний.
    floor — нижче цього нас не цікавить (пришвидшує пошук серед тисяч папок)."""
    if not q or not name:
        return 0.0
    if q == name:
        return 1.01
    sm = difflib.SequenceMatcher(None, autojunk=False)
    sm.set_seq2(q)
    full = _ratio(sm, name, floor - 0.01)
    best = full
    words, n = name.split(), len(q.split())
    if len(words) > 1:
        for i in range(len(words)):
            for m in {n, n + 1}:
                if i + m <= len(words):
                    best = max(best, _ratio(sm, " ".join(words[i:i + m]), (floor - 0.01) / 0.96) * 0.96)
    return best + 0.01 * full          # за рівності — та назва, що ближча цілком («stars_ref_11», а не «stars ref_reply»)


# ---------------------------------------------------------------------------
# Програми з меню Пуск
# ---------------------------------------------------------------------------
_JUNK = re.compile(r"\b(uninstall\w*|видалити|деинсталл\w*|удалить|help|довідка|справка|manual\w*|documentation|docs|"
                   r"readme|release notes|faq|website|homepage|online|install\w*|licen[cs]e|guide|руководство|новости|"
                   r"check for updates|about|get help|visit|сайт|samples?|configure|edit .* config)\b|卸载", re.I)
_JUNK_EXT = (".chm", ".pdf", ".url", ".html", ".htm", ".txt", ".ini", ".msi", ".rtf")
_apps: list[dict] = []
_apps_at = 0.0
_apps_lock = threading.Lock()


def _load_apps() -> list[dict]:
    ps = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                       timeout=45, creationflags=NO_WINDOW)
    data = json.loads(r.stdout.decode("utf-8", "replace") or "[]")
    out = []
    for d in data if isinstance(data, list) else [data]:
        name, aid = (d.get("Name") or "").strip(), (d.get("AppID") or "").strip()
        if not name or not aid or aid.lower().startswith(("http:", "https:")):
            continue
        if _JUNK.search(name) or aid.lower().endswith(_JUNK_EXT):
            continue
        out.append({"name": name, "id": aid, "key": key(name, strip_versions=True)})
    return out


def _refresh_apps():
    global _apps, _apps_at
    with _apps_lock:
        if _apps and time.time() - _apps_at < 30:
            return
        try:
            new = _load_apps()
        except Exception as e:
            print("Не вдалося прочитати меню Пуск:", e, flush=True)
            new = []
        if new:
            _apps, _apps_at = new, time.time()


def apps() -> list[dict]:
    if not _apps:
        _refresh_apps()
    elif time.time() - _apps_at > 600:          # встановив щось нове — підхопимо у фоні
        threading.Thread(target=_refresh_apps, daemon=True).start()
    return _apps


def _by_names(names: list[str]) -> dict | None:
    al, running = apps(), None
    for nm in names:
        low = nm.lower()
        hits = [a for a in al if a["name"].lower() == low] or [a for a in al if a["name"].lower().startswith(low)]
        if hits:
            if len(hits) > 1:      # два «Telegram» — беремо той, що вже запущений
                running = running if running is not None else _running()
                hits.sort(key=lambda a: a["id"].lower() not in running)
            return hits[0]
    return None


# Українські назви → назви в меню Пуск; procs — імена процесів (для «закрий»); web — запасний сайт
ALIASES = [
    (r"телеграм\w*|телега|телегу|тг|telegram", ["Telegram", "AyuGram", "Kotatogram"], ["telegram", "ayugram", "kotatogram"]),
    (r"аюграм\w*|ayugram", ["AyuGram"], ["ayugram"]),
    (r"котатограм\w*", ["Kotatogram"], ["kotatogram"]),
    (r"(?:гугл\s+)?хром\w*|chrome", ["Google Chrome"], ["chrome"]),
    (r"опер[ауі]\w*(?:\s+(?:джи\s*екс|gx))?", ["Браузер Opera GX", "Opera"], ["opera"]),
    (r"(?:майкрософт\s+)?ед[жш]\w*|edge", ["Microsoft Edge"], ["msedge"]),
    (r"тор(?:\s+браузер\w*)?|tor browser", ["Tor Browser"], ["firefox"]),
    (r"браузер\w*", ["Google Chrome", "Браузер Opera GX", "Microsoft Edge"], ["chrome", "opera", "msedge"]),
    (r"д[иі]скорд\w*|discord", ["Discord"], ["discord"]),
    (r"стім\w*|стим\w*|steam", ["Steam"], ["steam", "steamwebhelper"]),
    (r"епік\w*(?:\s+геймс\w*)?|epic(?:\s+games)?", ["Epic Games Launcher"], ["epicgameslauncher"]),
    (r"ворд\w*|word", ["Word"], ["winword"], "https://www.office.com/launch/word"),
    (r"ексел\w*|ексель\w*|excel", ["Excel"], ["excel"], "https://www.office.com/launch/excel"),
    (r"павер\s*поінт\w*|powerpoint", ["PowerPoint"], ["powerpnt"], "https://www.office.com/launch/powerpoint"),
    (r"блокнот\w*|нотпад\w*|notepad", ["Блокнот", "Notepad"], ["notepad"]),
    (r"калькулятор\w*", ["Калькулятор", "Calculator"], ["calculatorapp"]),
    (r"пейнт\w*|paint|малювалк\w*", ["Програма Paint", "Paint"], ["mspaint"]),
    (r"(?:файлов\w*\s+)?провідник\w*|експлорер\w*", ["Файловий провідник", "File Explorer"], []),
    (r"налаштуванн\w*|параметри(?:\s+(?:windows|віндовс))?|налаштунк\w*", ["Налаштування", "Settings"], ["systemsettings"]),
    (r"диспетчер\w*(?:\s+завдань)?|таск\s*менеджер\w*", ["Диспетчер завдань", "Task Manager"], ["taskmgr"]),
    (r"термінал\w*", ["Термінал", "Terminal"], ["windowsterminal"]),
    (r"командн\w* рядок|консол\w*|cmd|цмд", ["Командний рядок", "Command Prompt"], ["cmd"]),
    (r"пауер\s*шел\w*|павер\s*шел\w*|повершел\w*|powershell", ["Windows PowerShell"], ["powershell"]),
    (r"панел\w* керуванн\w*|контрол\w* панел\w*", ["Панель керування", "Control Panel"], []),
    (r"курсор\w*|cursor", ["Cursor"], ["cursor"]),
    (r"(?:в[іи]жуал|в[іи]зуал)\w*\s+студі\w*\s+код\w*|в[іи]ес\s*код\w*|вс\s*код\w*|vs\s*code", ["Visual Studio Code"], ["code"]),
    (r"(?:в[іи]жуал|в[іи]зуал)\w*\s+студі\w*", ["Visual Studio"], ["devenv"]),
    (r"фотошоп\w*|photoshop", ["Adobe Photoshop"], ["photoshop"]),
    (r"[іи]л+юстратор\w*|illustrator", ["Adobe Illustrator"], ["illustrator"]),
    (r"афтер\s*еф+ект\w*|after\s*effects|афтер", ["Adobe After Effects"], ["afterfx"]),
    (r"(?:фл|ефел|ефель|еф ел)\s*студі\w*|fl\s*studio|фрукт\w*", ["FL Studio"], ["fl64", "fl"]),
    (r"обс\w*(?:\s+студі\w*)?|obs(?:\s+studio)?", ["OBS Studio"], ["obs64"]),
    (r"вайбер\w*|viber", ["Viber"], ["viber"]),
    (r"(?:каунтер\s*страйк\w*|контр[аиуі]\w*|кс\s*го|ксго|кс|cs)(?:\s*(?:2|два))?|кс2|cs2", ["Counter-Strike 2"], ["cs2"]),
    (r"дот[аиу](?:\s*(?:2|два))?|dota(?:\s*2)?", ["Dota 2"], ["dota2"]),
    (r"роблокс\w*|roblox", ["Roblox"], ["robloxplayerbeta"]),
    (r"майнкрафт\w*|мінекрафт\w*|т\s*лаунчер\w*|tlauncher", ["TLauncher"], []),
    (r"б[іи]мк[ауи]|б[іи]м\s*(?:енджі|нджі|джі)\w*|beam\s*ng\w*", ["BeamNG.drive"], ["beamng.drive.x64"]),
    (r"б[іи]м\s*(?:мп|ем пе)\w*|beammp\w*", ["BeamMP-Launcher"], ["beammp-launcher"]),
    (r"(?:євро\s*трак\w*(?:\s+симулятор\w*)?|етс|ets)(?:\s*(?:2|два))?", ["Euro Truck Simulator 2"], ["eurotrucks2"]),
    (r"гар+[іи]\w*\s+мод\w*|гмод\w*|garry\w* mod", ["Garry's Mod"], ["gmod", "hl2"]),
    (r"(?:летал|лівел)\w*\s+компан\w*|lethal company", ["Lethal Company"], ["lethal company"]),
    (r"ліфтоф\w*|liftoff", ["Liftoff"], ["liftoff"]),
    (r"клод\w*|claude", ["Claude"], ["claude"]),
    (r"аутлук\w*|outlook|пошт[ауі]", ["Outlook"], ["olk", "outlook"]),
    (r"календар\w*", ["Календар", "Calendar"], []),
    (r"камер[ауі]", ["Камера", "Camera"], ["windowscamera"]),
    (r"медіапрогравач\w*|програвач\w*|плеєр\w*", ["Медіапрогравач", "Media Player"], []),
    (r"фотографії|переглядач\w* фото", ["Фотографії", "Photos"], []),
    (r"магазин\w*(?:\s+(?:windows|microsoft|майкрософт))?|майкрософт\s+стор\w*|microsoft store", ["Microsoft Store"], []),
    (r"нв[іи]д[іи]\w*|nvidia", ["NVIDIA App"], []),
    (r"нітро\s*сенс\w*|nitrosense", ["NitroSense"], []),
    (r"в[іи]нрар\w*|winrar", ["WinRAR"], ["winrar"]),
    (r"войсмод\w*|voicemod", ["Voicemod"], ["voicemod"]),
    (r"саундпад\w*|soundpad", ["Soundpad"], ["soundpad"]),
    (r"мул+вад\w*|впн|vpn", ["Mullvad VPN"], []),
    (r"[іи]кс\s*бокс\w*|xbox", ["XBOX", "Xbox"], []),
    (r"спот[іи]фа\w*|spotify", ["Spotify"], ["spotify"], "https://open.spotify.com"),
    (r"[іи]нкскейп\w*|inkscape", ["Inkscape"], ["inkscape"]),
    (r"протеус\w*|proteus", ["Proteus 8 Professional"], ["pds"]),
    (r"наліпк\w*|нотатк\w*|стікер\w*", ["Наліпки", "Sticky Notes"], []),
    (r"(?:майкрософт\s+)?ту\s*ду|to\s*do|справи", ["Microsoft To Do"], []),
    (r"ножиц\w*|засіб захоплення\w*|захоплення фрагмент\w*", ["Засіб захоплення фрагментів", "Snipping Tool"], []),
    (r"звукозапис\w*|диктофон\w*", ["Звукозаписувач", "Sound Recorder"], []),
]

SITES = [
    (r"ютуб\w*|youtube", "YouTube", "https://www.youtube.com"),
    (r"гугл(?:\s+пошук)?|google|пошуков\w*", "Google", "https://www.google.com"),
    (r"(?:гугл\s+)?(?:карт[иу]|мапи|мапу)|google maps", "Google Карти", "https://www.google.com/maps"),
    (r"(?:гугл\s+)?перекладач\w*|транслейт\w*|translate", "Перекладач", "https://translate.google.com"),
    (r"(?:г|дж)мейл\w*|gmail|(?:гугл|google)\s+пошт\w*", "Gmail", "https://mail.google.com"),
    (r"(?:гугл|google)\s+(?:диск|драйв)|google drive", "Google Диск", "https://drive.google.com"),
    (r"[іи]нстаграм\w*|[іи]нста|instagram", "Instagram", "https://www.instagram.com"),
    (r"т[іи]к\s*ток\w*|tiktok", "TikTok", "https://www.tiktok.com"),
    (r"фейсбук\w*|facebook|фб", "Facebook", "https://www.facebook.com"),
    (r"тв[іи]т+ер\w*|twitter|ікс|x", "X", "https://x.com"),
    (r"г[іи]тхаб\w*|github", "GitHub", "https://github.com"),
    (r"в[іи]к[іи]педі\w*|вікі|wikipedia", "Вікіпедію", "https://uk.wikipedia.org"),
    (r"чат\s*(?:гпт|джі пі ті|gpt)|chatgpt", "ChatGPT", "https://chatgpt.com"),
    (r"нетфл[іи]кс\w*|netflix", "Netflix", "https://www.netflix.com"),
    (r"тв[іи]ч\w*|twitch", "Twitch", "https://www.twitch.tv"),
    (r"ред+[іи]т\w*|reddit", "Reddit", "https://www.reddit.com"),
    (r"розетк\w*|rozetka", "Розетку", "https://rozetka.com.ua"),
    (r"олх|olx", "OLX", "https://www.olx.ua"),
    (r"(?:опен|open)\s*роутер\w*|openrouter", "OpenRouter", "https://openrouter.ai"),
    (r"(?:еле?вен|ilevn|eleven)\s*лабс\w*|elevenlabs", "ElevenLabs", "https://elevenlabs.io"),
    (r"(?:гугл|google)\s+(?:документи|докс|docs)", "Google Документи", "https://docs.google.com"),
    (r"монобанк\w*|моно", "Монобанк", "https://www.monobank.ua"),
    (r"п[іи]нтерест\w*|pinterest", "Pinterest", "https://www.pinterest.com"),
]


def _alias(q: str):
    for row in ALIASES:
        if re.fullmatch(row[0], q):
            return row
    return None


def _site(q: str):
    for pat, label, url in SITES:
        if re.fullmatch(pat, q):
            return label, url
    return None


# ---------------------------------------------------------------------------
# Папки й файли
# ---------------------------------------------------------------------------
KNOWN = [
    (r"завантаженн\w*|загрузк\w*|даунлоад\w*|downloads", "Завантаження", "downloads"),
    (r"робоч\w*\s+стіл\w*|робочого столу|десктоп\w*|desktop", "Робочий стіл", "desktop"),
    (r"(?:мої\s+)?документ\w*", "Документи", "documents"),
    (r"зображенн\w*|картинк\w*|малюнк\w*", "Зображення", "pictures"),
    (r"музик\w*", "Музика", "music"),
    (r"відео|відеозапис\w*", "Відео", "videos"),
    (r"скр[іи]н\w*|знімк\w* екран\w*", "Знімки екрана", "screenshots"),
    (r"кошик\w*|смітник\w*", "Кошик", "shell:RecycleBinFolder"),
    (r"цей пк|мій пк|мій компютер|компютер|цей компютер|диски", "Цей ПК", "shell:MyComputerFolder"),
]
DRIVE_WORDS = {"c": "C", "с": "C", "це": "C", "сі": "C", "ц": "C", "d": "D", "д": "D", "де": "D", "ді": "D",
               "e": "E", "е": "E", "і": "E", "f": "F", "ф": "F", "еф": "F", "g": "G", "же": "G", "джі": "G",
               "h": "H", "аш": "H", "ейч": "H", "х": "H", "ха": "H"}
SAFE_EXT = {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".txt", ".md", ".rtf", ".csv",
            ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".heic", ".svg", ".psd", ".ai", ".mp4", ".mkv", ".mov",
            ".avi", ".webm", ".mp3", ".wav", ".flac", ".m4a", ".ogg", ".zip", ".rar", ".7z", ".flp", ".aep"}
SKIP_DIRS = {"appdata", "node_modules", "__pycache__", "windows", "program files", "program files (x86)",
             "programdata", "system volume information", "$recycle.bin", "recovery", "perflogs", "venv", ".venv",
             "site-packages", "$windows.~ws", "$winreagent", "msocache", "config.msi"}
_idx: dict = {"at": 0.0, "folders": [], "files": []}
_idx_lock = threading.Lock()


def _scan():
    folders, files = [], []
    roots = [(known_folder(n), d, n in ("desktop", "documents", "downloads"))
             for n, d in (("desktop", 2), ("documents", 2), ("downloads", 2), ("pictures", 1), ("music", 1),
                          ("videos", 1))]
    roots.append((os.path.expanduser("~"), 1, False))
    for letter in "CDEFGHIJ":                       # корені локальних дисків (H:\Users, H:\steam games…)
        if os.path.isdir(f"{letter}:\\") and ctypes.windll.kernel32.GetDriveTypeW(f"{letter}:\\") == 3:
            roots.append((f"{letter}:\\", 1, False))
    seen = set()

    def walk(path, depth, with_files, level=0):
        try:
            entries = list(os.scandir(path))
        except OSError:
            return
        for e in entries:
            name = e.name
            if name.startswith((".", "$", "~")) or name.lower() in SKIP_DIRS:
                continue
            try:
                if e.is_dir(follow_symlinks=False):
                    p = os.path.normcase(e.path)
                    if p in seen:
                        continue
                    seen.add(p)
                    folders.append({"name": name, "path": e.path, "key": key(name.replace("_", " ")), "depth": level})
                    if depth > 1 and len(folders) < 6000:
                        walk(e.path, depth - 1, with_files, level + 1)
                elif with_files and os.path.splitext(name)[1].lower() in SAFE_EXT:
                    stem = os.path.splitext(name)[0]
                    files.append({"name": name, "path": e.path, "key": key(stem.replace("_", " "))})
            except OSError:
                continue

    for root, depth, with_files in roots:
        if root and os.path.isdir(root):
            walk(root, depth, with_files)
    return folders, files


def _index() -> dict:
    with _idx_lock:
        if time.time() - _idx["at"] > 300:
            _idx["folders"], _idx["files"] = _scan()
            _idx["at"] = time.time()
        return _idx


def prewarm():
    """Програми з меню Пуск і список папок — заздалегідь, щоб перша команда була миттєвою."""
    def run():
        apps()
        _index()
    threading.Thread(target=run, daemon=True).start()


# ---------------------------------------------------------------------------
# Розпізнавання цілі: що саме відкрити
# ---------------------------------------------------------------------------
def _clean(q: str) -> str:
    q = q.strip().lower().replace("’", "").replace("'", "").replace("ʼ", "")
    for _ in range(3):
        q = re.sub(r"^(?:мені|нам|будь ласка|швиденько|швидко|ну|кубик|ще|цю|цей|ось)\s+", "", q)
        q = re.sub(r"\s+(?:будь ласка|мені|швидше|швиденько|зараз|пліз|please|ще раз|на компі|на компютері|на пк)$", "", q)
    return q.strip()


HINTS = [(r"(?:програм\w*|додаток|застосунок|апку|гру|гра)", {"app"}),
         (r"(?:папк\w*|теку|теки|директорі\w*|каталог)", {"folder"}),
         (r"(?:файл\w*|документ)", {"file"}),
         (r"(?:сайт\w*|сторінк\w*|вебсайт\w*)", {"site"})]


def _hint(q: str):
    for pat, kinds in HINTS:
        m = re.match(rf"^{pat}\s+(.+)$", q)
        if m:
            return kinds, m.group(1).strip()
    return None, q


def _target_app(a: dict) -> dict:
    return {"kind": "app", "label": label(a["name"]), "id": a["id"]}


def resolve(q: str, kinds: set[str], fuzzy: bool = True, threshold: float = 0.8) -> dict | None:
    """Ціль для відкриття або None. q — уже очищена фраза («телеграм», «папку завантаження» → «завантаження»)."""
    q = _clean(q)
    if not q:
        return None
    if "app" in kinds:
        row = _alias(q)
        if row:
            a = _by_names(row[1])
            if a:
                return _target_app(a)
            if len(row) > 3:                                   # програми немає — веб-версія
                return {"kind": "site", "label": f"{row[1][0]} онлайн", "url": row[3]}
            raise PCError(f"{row[1][0]} не встановлено на цьому компʼютері.")
    if "site" in kinds:
        s = _site(q)
        if s:
            return {"kind": "site", "label": s[0], "url": s[1]}
        if re.fullmatch(r"(?:https?://)?(?:[a-z0-9-]+\.)+[a-z]{2,}(?:/\S*)?", q):
            return {"kind": "site", "label": re.sub(r"^https?://", "", q).split("/")[0], "url": _safe_url(q)}
    if "folder" in kinds:
        for pat, label, where in KNOWN:
            if re.fullmatch(pat, q):
                path = where if where.startswith("shell:") else known_folder(where)
                if path:
                    return {"kind": "folder", "label": label, "path": path}
        m = re.fullmatch(r"(?:локальн\w*\s+)?диск\w*\s+(\w+)", q)
        if m and DRIVE_WORDS.get(m.group(1)) and os.path.isdir(DRIVE_WORDS[m.group(1)] + ":\\"):
            letter = DRIVE_WORDS[m.group(1)]
            return {"kind": "folder", "label": f"диск {letter}", "path": letter + ":\\"}
    if not fuzzy:
        return None
    qk = key(q.replace("_", " "))
    if len(qk.replace(" ", "")) < 3:
        return None
    best, best_s = None, threshold - 0.001
    # за рівності — програма, потім папка (ближча до кореня), і лише потім файл
    if "app" in kinds:
        for a in apps():
            s = score(qk, a["key"], best_s)
            if s > best_s:
                best, best_s = _target_app(a), s
    if "folder" in kinds:
        for f in _index()["folders"]:
            s = score(qk, f["key"], best_s + 0.01 + 0.005 * f["depth"]) - 0.01 - 0.005 * f["depth"]
            if s > best_s:
                best, best_s = {"kind": "folder", "label": f["name"], "path": f["path"]}, s
    if "file" in kinds:
        pen = 0.02 if kinds == {"file"} else 0.06          # без слова «файл» — файл лише за майже точним збігом
        for f in _index()["files"]:
            s = score(qk, f["key"], best_s + pen) - pen
            if s > best_s:
                best, best_s = {"kind": "file", "label": f["name"], "path": f["path"]}, s
    return best


def suggestions(q: str, kinds: set[str], n: int = 3) -> list[str]:
    qk = key(_clean(q).replace("_", " "))
    pool = []
    if "app" in kinds:
        pool += [(a["key"], label(a["name"])) for a in apps()]
    if "folder" in kinds:
        pool += [(f["key"], f["name"]) for f in _index()["folders"]]
    if "file" in kinds:
        pool += [(f["key"], f["name"]) for f in _index()["files"]]
    ranked = sorted({(round(score(qk, k, 0.55), 3), p) for k, p in pool}, reverse=True)
    return [p for s, p in ranked[:n] if s >= 0.55]


def label(name: str) -> str:
    """Як назву програми сказати вголос: «Програма Paint» → «Paint», «OBS Studio (64bit)» → «OBS Studio»."""
    name = re.sub(r"\s*\((?:64|32)\s*-?bit\)|\s*\(x(?:64|86)\)|[®™]", "", name)
    return re.sub(r"^Програма\s+", "", name).strip()


def _safe_url(u: str) -> str:
    u = u.strip()
    if not re.match(r"^https?://", u, re.I):
        u = "https://" + u
    if not re.match(r"^https?://[^\s\"'<>]+$", u, re.I):
        raise PCError("Це не схоже на адресу сайту.")
    return urllib.parse.quote(u, safe=":/?&=%#+-._~@!$()*;")


def launch(t: dict):
    if t["kind"] == "app":
        aid = t["id"]
        if re.match(r"^[a-z][a-z0-9+.-]*://", aid, re.I):     # ігри Steam: steam://rungameid/…
            _open(aid)
        else:
            _explorer("shell:AppsFolder\\" + aid)
    elif t["kind"] == "site":
        _open(t["url"])
    else:
        (_open if t["kind"] == "file" else _explorer)(t["path"])


def _open_phrase(ts: list[dict]) -> str:
    parts = []
    for t in ts:
        if t["kind"] == "folder":
            parts.append(f"папку {t['label']}" if not t["label"].startswith(("диск", "Цей", "Кошик")) else t["label"])
        elif t["kind"] == "file":
            parts.append(f"файл {t['label']}")
        else:
            parts.append(t["label"])
    what = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " і " + parts[-1]
    if all(t["kind"] == "app" for t in ts):
        return random.choice(["Відкриваю {}.", "Запускаю {}.", "Секунду — {}."]).format(what)
    return random.choice(["Відкриваю {}.", "Готово, відкриваю {}."]).format(what)


def open_many(q: str, kinds: set[str], fuzzy: bool = True, threshold: float = 0.8) -> str:
    """«телеграм і хром» → відкрити обидва. PCNotFound, якщо хоч щось не впізнано."""
    t = resolve(q, kinds, fuzzy, threshold)
    ts = [t] if t else None
    if not ts and re.search(r"\s(?:і|й|та|а також)\s", q):
        parts = [p for p in re.split(r"\s+(?:і|й|та|а також)\s+", q) if p.strip()]
        found = [resolve(p, kinds, fuzzy, threshold) for p in parts]
        if all(found):
            ts = found
    if not ts:
        sug = suggestions(q, kinds)
        hint = f" Може, {' чи '.join(sug)}?" if sug else ""
        raise PCNotFound(f"Не знайшов «{_clean(q)}».{hint}")
    for t in ts:
        launch(t)
    return _open_phrase(ts)


# ---- інтерфейс для ШІ (та для правил) ----
def open_app(name: str) -> str:
    return open_many(name, {"app"}, threshold=0.7)


def open_folder(name: str) -> str:
    return open_many(name, {"folder"}, threshold=0.7)


def open_file(name: str) -> str:
    return open_many(name, {"file"}, threshold=0.72)


def open_site(site: str) -> str:
    return open_many(site, {"site"}, fuzzy=False)


def search(engine: str, query: str) -> str:
    query = query.strip()
    if not query:
        raise PCError("Що саме шукати?")
    if engine == "youtube":
        _open("https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(query))
        return f"Шукаю на ютубі: {query}."
    _open("https://www.google.com/search?q=" + urllib.parse.quote_plus(query))
    return f"Шукаю в гуглі: {query}."


# ---------------------------------------------------------------------------
# Закриття
# ---------------------------------------------------------------------------
PROTECT_TITLE = re.compile(r"кубик|kubik|джарвіс|jarvis|server\.py|start\.bat", re.I)
PROTECT_EXE = {"explorer", "dwm", "csrss", "winlogon", "lsass", "services", "svchost", "sihost", "python", "pythonw",
               "py", "shellexperiencehost", "startmenuexperiencehost", "searchhost", "textinputhost", "lockapp",
               "applicationframehost", "conhost", "openconsole"}


def _mine(w: dict) -> bool:
    return w["pid"] == os.getpid() or bool(PROTECT_TITLE.search(w["title"]))


def _short(title: str) -> str:
    title = re.sub(r"\s+[-—–|]\s+.*$", "", title).strip() if len(title) > 30 else title
    return title[:40]


def close_app(name: str, force: bool = False, strict: bool = False) -> str:
    q = _clean(name)
    q = re.sub(r"^(?:програм\w*|додаток|застосунок|гру|вікн\w*)\s+", "", q).strip()
    wins = _windows()
    if re.fullmatch(r"(?:всі\s+|усі\s+)?(?:провідник\w*|папк[уи]|вікна провідника|всі папки)", q):
        hit = [w for w in wins if w["cls"] == "CabinetWClass"]
        if not hit:
            raise PCError("Відкритих папок немає.")
        for w in hit:
            _close(w)
        return "Закрив папки." if len(hit) > 1 else "Закрив папку."
    row = _alias(q)
    label, procs, app = None, set(), None
    if row:
        procs, label = set(row[2]), row[1][0]
        app = _by_names(row[1])
    elif not strict:
        t = resolve(q, {"app"}, threshold=0.8)
        if t:
            app, label = {"name": t["label"], "id": t["id"]}, t["label"]
    if app:
        label = app["name"] if not row else label
        if app["id"].lower().endswith(".exe"):
            procs.add(os.path.splitext(os.path.basename(app["id"]))[0].lower())
    qk = key(q)

    def match(w):
        if w["exe"] in procs:
            return True
        if label and label.lower() in w["title"].lower():
            return True
        if not strict and not row and len(qk) >= 3:     # «закрий айдотматрікс» — за назвою вікна чи процесу
            return max(score(qk, key(w["exe"])), score(qk, key(_short(w["title"])))) >= 0.82
        return False

    hit = [w for w in wins if match(w) and w["cls"] != "CabinetWClass"]
    if not hit and not label:
        raise PCNotFound(f"Не бачу відкритого вікна «{q}».")
    mine = [w for w in hit if _mine(w)]
    # системні процеси не чіпаємо; ApplicationFrameHost — рамка UWP-вікон (Калькулятор, Налаштування), їх закрити можна
    hit = [w for w in hit if not _mine(w) and (w["exe"] not in PROTECT_EXE or w["exe"] == "applicationframehost")]
    if hit and not label:
        label = _short(hit[0]["title"])
    if not hit:
        if mine:
            raise PCError(f"У {label} зараз відкритий я сам — це вікно не закриватиму.")
        raise PCError(f"{label} зараз не відкрито.")
    pids = sorted({w["pid"] for w in hit if w["exe"] not in PROTECT_EXE})
    if force and pids:
        for pid in pids:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)
        said = f"Примусово закрив {label}."
    else:
        for w in hit:
            _close(w)       # WM_CLOSE — як натиснути хрестик
        said = f"Закриваю {label}."
    if mine:
        said += " Вікно зі мною лишив."
    return said


def close_window() -> str:
    fg = user32.GetForegroundWindow()
    w = next((w for w in _windows() if w["hwnd"] == fg), None)
    if not w:
        raise PCError("Не бачу активного вікна.")
    if _mine(w):
        raise PCError("Це ж моє вікно — себе не закриватиму. Скажи, яку програму закрити.")
    _close(w)
    return f"Закриваю {_short(w['title'])}."


def minimize_all() -> str:
    _combo(0x5B, 0x44)        # Win+D
    return "Згорнув усі вікна."


# ---------------------------------------------------------------------------
# Звук: гучність системи (Core Audio через COM) і медіаклавіші
# ---------------------------------------------------------------------------
def _vcall(obj, idx, argtypes, *args):
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *argtypes)(vtbl[idx])(obj, *args)


def _release(obj):
    if obj and obj.value:
        vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])(obj)


class _Volume:
    """IAudioEndpointVolume динаміків за замовчуванням."""

    def __enter__(self):
        hr = ole32.CoInitializeEx(None, 0x2)
        self.uninit = hr in (0, 1)
        enum, dev, self.vol = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        try:
            hr = ole32.CoCreateInstance(ctypes.byref(GUID.of("BCDE0395-E52F-467C-8E3D-C4579291692E")), None, 1,
                                        ctypes.byref(GUID.of("A95664D2-9614-4F35-A746-DE8DB63617E6")),
                                        ctypes.byref(enum))
            if hr != 0:
                raise OSError(f"MMDeviceEnumerator {hr:#x}")
            _vcall(enum, 4, [ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)], 0, 1, ctypes.byref(dev))
            _vcall(dev, 3, [ctypes.POINTER(GUID), wt.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                   ctypes.byref(GUID.of("5CDF2C82-841E-4546-9722-0CF74078229A")), 23, None, ctypes.byref(self.vol))
        except Exception:
            self.__exit__()
            raise
        finally:
            _release(dev)
            _release(enum)
        return self

    def __exit__(self, *exc):
        _release(self.vol)
        self.vol = ctypes.c_void_p()
        if self.uninit:
            ole32.CoUninitialize()
            self.uninit = False

    def get(self) -> int:
        f = ctypes.c_float()
        _vcall(self.vol, 9, [ctypes.POINTER(ctypes.c_float)], ctypes.byref(f))
        return round(f.value * 100)

    def set(self, pct: int):
        _vcall(self.vol, 7, [ctypes.c_float, ctypes.c_void_p], max(0.0, min(1.0, pct / 100)), None)

    def muted(self) -> bool:
        b = wt.BOOL()
        _vcall(self.vol, 15, [ctypes.POINTER(wt.BOOL)], ctypes.byref(b))
        return bool(b.value)

    def mute(self, on: bool):
        _vcall(self.vol, 14, [wt.BOOL, ctypes.c_void_p], bool(on), None)


MEDIA_VK = {"play_pause": 0xB3, "next": 0xB0, "previous": 0xB1, "stop": 0xB2}
MEDIA_SAY = {"play_pause": "Готово.", "next": "Наступний трек.", "previous": "Попередній трек.", "stop": "Зупинив."}


def media(action: str, value: int = 0) -> str:
    if action in MEDIA_VK:
        _key(MEDIA_VK[action])
        return MEDIA_SAY[action]
    try:
        with _Volume() as v:
            cur = v.get()
            if action == "get_volume":
                return "Звук вимкнено." if v.muted() else f"Гучність {_pct(cur)}."
            if action == "mute":
                v.mute(True)
                return "Вимкнув звук."
            if action == "unmute":
                v.mute(False)
                return f"Звук увімкнено, гучність {_pct(cur)}."
            if action == "set_volume":
                new = max(0, min(100, int(value)))
            elif action == "volume_up":
                new = min(100, cur + (abs(int(value)) or 10))
            elif action == "volume_down":
                new = max(0, cur - (abs(int(value)) or 10))
            else:
                raise PCError(f"Не знаю дії {action}.")
            v.set(new)
            if new > 0 and v.muted():
                v.mute(False)
            return f"Гучність {_pct(new)}."
    except PCError:
        raise
    except Exception as e:   # немає Core Audio — медіаклавішами (крок 2 %)
        print("Гучність через COM недоступна:", e, flush=True)
        if action in ("mute", "unmute"):
            _key(0xAD)
            return "Перемкнув звук."
        if action == "volume_up":
            _key(0xAF, max(1, (abs(int(value)) or 10) // 2))
            return "Голосніше."
        if action == "volume_down":
            _key(0xAE, max(1, (abs(int(value)) or 10) // 2))
            return "Тихіше."
        if action == "set_volume":
            _key(0xAE, 50)
            _key(0xAF, max(0, min(100, int(value))) // 2)
            return f"Гучність {_pct(value)}."
        raise PCError("Не вдалося дізнатись гучність.")


# ---------------------------------------------------------------------------
# Скріншот, друк тексту, стан системи
# ---------------------------------------------------------------------------
_last_shot = ""


def screenshot() -> str:
    global _last_shot
    from PIL import ImageGrab
    img = ImageGrab.grab(all_screens=True)
    folder = known_folder("screenshots") or os.path.join(known_folder("pictures") or os.path.expanduser("~"), "Screenshots")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"Кубик {dt.datetime.now():%Y-%m-%d %H-%M-%S}.png")
    img.save(path)
    _last_shot = path
    return "Клац! Скріншот у папці Знімки екрана. Скажи «покажи скріншот», щоб відкрити."


def open_last_screenshot() -> str:
    if _last_shot and os.path.exists(_last_shot):
        _open(_last_shot)
        return "Відкриваю скріншот."
    folder = known_folder("screenshots")
    if folder:
        _explorer(folder)
        return "Відкриваю папку зі скріншотами."
    raise PCError("Скріншотів ще немає.")


def _send_text(text: str):
    seq = []
    for ch in text:
        if ch == "\n":
            for fl in (0, 2):
                seq.append(INPUT(type=1, u=_INPUTU(ki=KEYBDINPUT(0x0D, 0, fl, 0, 0))))
            continue
        data = ch.encode("utf-16-le")
        for i in range(0, len(data), 2):
            unit = int.from_bytes(data[i:i + 2], "little")
            for fl in (4, 4 | 2):                       # KEYEVENTF_UNICODE (+ KEYUP)
                seq.append(INPUT(type=1, u=_INPUTU(ki=KEYBDINPUT(0, unit, fl, 0, 0))))
    arr = (INPUT * len(seq))(*seq)
    user32.SendInput(len(seq), arr, ctypes.sizeof(INPUT))


def _fg_is_mine() -> bool:
    fg = user32.GetForegroundWindow()
    w = next((w for w in _windows() if w["hwnd"] == fg), None)
    return bool(w and _mine(w))


def type_text(text: str) -> str:
    """Надрукувати текст в активному вікні. Якщо активне вікно — сам Кубик, чекаємо, поки перейдеш у потрібне."""
    text = text.strip()[:1000]
    if not text:
        raise PCError("Що надрукувати?")
    if not _fg_is_mine():
        _send_text(text)
        return "Надрукував."

    def later():
        for _ in range(40):                     # до 8 секунд
            time.sleep(0.2)
            if not _fg_is_mine():
                time.sleep(0.4)
                _send_text(text)
                return
    threading.Thread(target=later, daemon=True).start()
    return "Перейди у вікно, куди друкувати, — і я надрукую."


def system_status() -> str:
    a, b, c = ctypes.c_ulonglong(), ctypes.c_ulonglong(), ctypes.c_ulonglong()
    kernel32.GetSystemTimes(ctypes.byref(a), ctypes.byref(b), ctypes.byref(c))
    i1, t1 = a.value, b.value + c.value
    time.sleep(0.4)
    kernel32.GetSystemTimes(ctypes.byref(a), ctypes.byref(b), ctypes.byref(c))
    busy = 1 - (a.value - i1) / max(1, (b.value + c.value) - t1)
    m = MEMORYSTATUSEX()
    m.dwLength = ctypes.sizeof(m)
    kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    used = (m.total - m.avail) / 2 ** 30
    said = (f"Процесор завантажений на {_pct(round(busy * 100))}, памʼять — на {m.dwMemoryLoad}: "
            f"зайнято {str(round(used, 1)).replace('.', ',')} з {m.total / 2 ** 30:.0f} гігабайт.")
    p = POWERSTATUS()
    if kernel32.GetSystemPowerStatus(ctypes.byref(p)) and p.flag != 128 and p.pct <= 100:
        said += f" Батарея {_pct(p.pct)}" + (", заряджається." if p.ac == 1 else ".")
    return said


# ---------------------------------------------------------------------------
# Живлення: блокування одразу; сон, вимкнення, перезавантаження — після «так»
# ---------------------------------------------------------------------------
_pending: dict | None = None
POWER_ASK = {"shutdown": "вимкнути компʼютер", "restart": "перезавантажити компʼютер", "sleep": "приспати компʼютер"}


def lock() -> str:
    user32.LockWorkStation()
    return "Заблокував компʼютер."


SLEEP_SAY = ("Засинаю. Розбудиш будь-якою клавішею або кнопкою «Розбудити компʼютер» на сторінці годинника "
             "з телефона, а до будильника годинник розбудить мене сам.")


def sleep_soon(seconds: float = 1.0):
    """Справжній сон (S3) — за мить, коли Джарвіс уже договорив."""
    threading.Timer(seconds, _sleep_now).start()


def wake_screen(unlock: bool = False) -> str:
    """Увімкнути екран. Розблокувати Windows (ввести PIN) голосом не можна — інакше будь-хто міг би це зробити;
    але поки Джарвіс не дає ПК заснути, Windows і не блокується — екран вмикається одразу на робочий стіл."""
    import power
    was_off = power.display_state == 0
    power.wake_display()
    if power.locked:
        return ("Екран увімкнув. Windows заблокована — введи PIN: голосом розблоковувати не можна, "
                "інакше будь-хто міг би це зробити.")
    if unlock:
        return "Готово, робочий стіл перед тобою." if was_off else "Компʼютер і так розблокований."
    return "Екран увімкнув." if was_off else "Я тут!"


def request_power(action: str, delay: int = 0) -> str:
    """Не виконує одразу — запамʼятовує й просить підтвердження."""
    global _pending
    if action == "cancel":
        return cancel_power()
    if action not in POWER_ASK:
        raise PCError("Невідома дія.")
    _pending = {"action": action, "delay": max(0, int(delay)), "at": time.time()}
    when = f" через {_human(delay)}" if delay else ""
    return f"Точно {POWER_ASK[action]}{when}? Скажи «так»."


def has_pending() -> bool:
    return bool(_pending and time.time() - _pending["at"] < 90)


def confirm_pending(t: str) -> str | None:
    """Відповідь на «Точно вимкнути?». Не «так» і не «ні» — запит скасовано, команду обробляємо як звичайну."""
    global _pending
    p, _pending = _pending, None
    if not p or time.time() - p["at"] > 90:
        return None
    if re.search(r"\b(ні|нє|не треба|не потрібно|скасуй|відміна|відміни|передумав|не вимикай|не роби)\b", t):
        return "Добре, нічого не роблю."
    if re.search(r"\b(так|да|ага|угу|підтверджую|давай|точно|вимикай|перезавантажуй|присипляй|звісно|авжеж|впевнений)\b", t):
        return _do_power(p["action"], p["delay"])
    return None


def _shutdown_privilege():
    h = wt.HANDLE()
    if advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x20 | 0x8, ctypes.byref(h)):
        tp = TOKEN_PRIVILEGES(1, LUID(), 2)                     # SE_PRIVILEGE_ENABLED
        advapi32.LookupPrivilegeValueW(None, "SeShutdownPrivilege", ctypes.byref(tp.luid))
        advapi32.AdjustTokenPrivileges(h, False, ctypes.byref(tp), 0, None, None)
        kernel32.CloseHandle(h)


def _sleep_now():
    _shutdown_privilege()
    ctypes.WinDLL("powrprof").SetSuspendState(False, False, False)


_sleep_timer: threading.Timer | None = None


def _do_power(action: str, delay: int) -> str:
    global _sleep_timer
    if action == "sleep":
        if _sleep_timer:
            _sleep_timer.cancel()
        _sleep_timer = threading.Timer(max(5, delay), _sleep_now)   # спершу договорю
        _sleep_timer.daemon = True
        _sleep_timer.start()
        return "Присипляю компʼютер. Добраніч!" if not delay else f"Добре, присплю компʼютер через {_human(delay)}."
    secs = max(30, delay)
    flag = "/s" if action == "shutdown" else "/r"
    msg = "Кубик вимикає компʼютер." if action == "shutdown" else "Кубик перезавантажує компʼютер."
    r = subprocess.run(["shutdown", flag, "/t", str(secs), "/c", msg + " Скасувати: скажи «скасуй вимкнення»."],
                       capture_output=True, creationflags=NO_WINDOW)
    if r.returncode not in (0,):
        raise PCError("Windows не дала запланувати вимкнення.")
    verb = "Вимкну" if action == "shutdown" else "Перезавантажу"
    return f"{verb} компʼютер через {_human(secs)}. Передумаєш — скажи «скасуй вимкнення»."


def cancel_power() -> str:
    global _sleep_timer, _pending
    _pending = None
    slept = bool(_sleep_timer and _sleep_timer.is_alive())
    if _sleep_timer:
        _sleep_timer.cancel()
        _sleep_timer = None
    r = subprocess.run(["shutdown", "/a"], capture_output=True, creationflags=NO_WINDOW)
    if r.returncode == 0:
        return "Скасував вимкнення."
    return "Добре, не присипляю." if slept else "Вимкнення й так не заплановано."


# ---------------------------------------------------------------------------
# Налаштування Windows (лише відкрити потрібну сторінку — нічого не змінюємо)
# ---------------------------------------------------------------------------
SETTINGS = [
    (r"wi-?fi|вайфа\w*|вай фа\w*|бездротов\w*", "Wi-Fi", "ms-settings:network-wifi"),
    (r"мереж\w*|інтернет\w*", "мережі", "ms-settings:network"),
    (r"блют\w*|bluetooth|пристро\w*", "Bluetooth і пристроїв", "ms-settings:bluetooth"),
    (r"звук\w*|аудіо|гучн\w*|динамік\w*|мікрофон\w*", "звуку", "ms-settings:sound"),
    (r"екран\w*|дисплей\w*|монітор\w*|розділенн\w*|роздільн\w*", "екрана", "ms-settings:display"),
    (r"батаре\w*|живленн\w*|енерг\w*|акумулятор\w*", "живлення", "ms-settings:powersleep"),
    (r"оновленн\w*|апдейт\w*|windows update", "оновлень", "ms-settings:windowsupdate"),
    (r"персоналізац\w*|фон\w*|шпалер\w*|тем[ауи]", "персоналізації", "ms-settings:personalization"),
    (r"програм\w*|додатк\w*|застосунк\w*", "програм", "ms-settings:appsfeatures"),
    (r"автозапуск\w*|автозавантаженн\w*", "автозапуску", "ms-settings:startupapps"),
    (r"сповіщенн\w*|повідомленн\w*", "сповіщень", "ms-settings:notifications"),
    (r"мов\w*|клавіатур\w*|розкладк\w*", "мови", "ms-settings:regionlanguage"),
    (r"дат\w*|час\w*", "дати й часу", "ms-settings:dateandtime"),
    (r"миш\w*|тачпад\w*|сенсорн\w*", "миші", "ms-settings:mousetouchpad"),
    (r"принтер\w*|друк\w*", "принтерів", "ms-settings:printers"),
    (r"памʼят\w*|памят\w*|сховищ\w*|диск\w*", "сховища", "ms-settings:storagesense"),
    (r"конфіденційн\w*|приватн\w*|дозвол\w*", "конфіденційності", "ms-settings:privacy"),
    (r"облік\w*|акаунт\w*|аккаунт\w*", "облікових записів", "ms-settings:accounts"),
    (r"нічн\w* світл\w*|нічний режим екрана", "нічного світла", "ms-settings:nightlight"),
    (r"ігр\w*|ігрові|game", "ігор", "ms-settings:gaming-gamebar"),
]


def open_settings(what: str) -> str:
    w = _clean(what)
    for pat, label, uri in SETTINGS:
        if re.fullmatch(rf"(?:{pat})(?:\s+\w+)?", w) or re.search(rf"\b(?:{pat})\b", w):
            _open(uri)
            return f"Відкриваю налаштування {label}."
    _open("ms-settings:")
    return "Відкриваю налаштування."


# ---------------------------------------------------------------------------
# Яскравість екрана ноутбука (WMI; зовнішні монітори так не вміють)
# ---------------------------------------------------------------------------
def _ps(cmd: str) -> str:
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd], capture_output=True,
                       timeout=15, creationflags=NO_WINDOW)
    return r.stdout.decode("utf-8", "replace").strip()


def screen_brightness(level: int | None = None, delta: int = 0) -> str:
    cur = _ps("(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -ErrorAction Stop | "
              "Select-Object -First 1).CurrentBrightness")
    if not cur.isdigit():
        raise PCError("Цей екран не дає змінювати яскравість програмно — лише кнопками монітора.")
    if level is None and not delta:
        return f"Яскравість екрана {_pct(int(cur))}."
    new = max(0, min(100, int(level) if level is not None else int(cur) + int(delta)))
    _ps("Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | "
        f"Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{{Timeout=1; Brightness={new}}} | Out-Null")
    return f"Яскравість екрана {_pct(new)}."


# ---------------------------------------------------------------------------
# Гарячі клавіші для активного вікна: вкладки, вікна, копіювати/вставити
# ---------------------------------------------------------------------------
VK = {"ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "tab": 0x09, "enter": 0x0D, "esc": 0x1B, "f5": 0x74,
      "f11": 0x7A, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "pgup": 0x21, "pgdn": 0x22, "home": 0x24,
      "end": 0x23, "space": 0x20}
HOTKEYS = {   # назва → (клавіші, що сказати, чи не можна тиснути в самому Кубику)
    "new_tab": (("ctrl", "T"), "Нова вкладка.", True),
    "close_tab": (("ctrl", "W"), "Закрив вкладку.", True),
    "reopen_tab": (("ctrl", "shift", "T"), "Повернув закриту вкладку.", True),
    "next_tab": (("ctrl", "tab"), "Наступна вкладка.", True),
    "prev_tab": (("ctrl", "shift", "tab"), "Попередня вкладка.", True),
    "reload": (("f5",), "Оновлюю сторінку.", True),
    "back": (("alt", "left"), "Назад.", True),
    "forward": (("alt", "right"), "Вперед.", True),
    "fullscreen": (("f11",), "Повний екран.", True),
    "switch_window": (("alt", "tab"), "Перемкнув вікно.", False),
    "maximize": (("win", "up"), "Розгорнув вікно.", True),
    "minimize": (("win", "down"), "Згорнув вікно.", True),
    "copy": (("ctrl", "C"), "Скопіював.", True),
    "paste": (("ctrl", "V"), "Вставив.", True),
    "select_all": (("ctrl", "A"), "Виділив усе.", True),
    "undo": (("ctrl", "Z"), "Скасував дію.", True),
    "save": (("ctrl", "S"), "Зберіг.", True),
    "scroll_down": (("pgdn",), "Гортаю вниз.", True),
    "scroll_up": (("pgup",), "Гортаю вгору.", True),
    "top": (("ctrl", "home"), "На початок.", True),
    "bottom": (("ctrl", "end"), "У кінець.", True),
    "enter": (("enter",), "Натиснув Enter.", True),
    "escape": (("esc",), "Натиснув Escape.", True),
    "play_space": (("space",), "Готово.", True),
}


def hotkey(name: str) -> str:
    """Натиснути комбінацію в активному вікні. Якщо зараз на передньому плані сам Кубик — чекаємо до 8 с,
    поки користувач перейде в потрібне вікно (інакше «закрий вкладку» закрила б сторінку Кубика)."""
    if name not in HOTKEYS:
        raise PCError("Не знаю такої комбінації.")
    keys, said, guard = HOTKEYS[name]
    codes = [VK.get(k) or ord(k) for k in keys]
    if guard and _fg_is_mine():
        def later():
            for _ in range(40):
                time.sleep(0.2)
                if not _fg_is_mine():
                    time.sleep(0.3)
                    _combo(*codes)
                    return
        threading.Thread(target=later, daemon=True).start()
        return "Перейди у потрібне вікно — і я натисну."
    _combo(*codes)
    return said


# ---------------------------------------------------------------------------
# Буфер обміну
# ---------------------------------------------------------------------------
def _clip_open() -> bool:
    for _ in range(10):
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.05)
    return False


def clipboard_get() -> str:
    user32.GetClipboardData.restype = wt.HANDLE
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [wt.HANDLE]
    kernel32.GlobalUnlock.argtypes = [wt.HANDLE]
    if not _clip_open():
        raise PCError("Буфер обміну зараз зайнятий.")
    try:
        h = user32.GetClipboardData(13)              # CF_UNICODETEXT
        if not h:
            return ""
        p = kernel32.GlobalLock(h)
        try:
            return ctypes.wstring_at(p) if p else ""
        finally:
            kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()


def clipboard_set(text: str) -> str:
    text = (text or "")[:20000]
    data = ctypes.create_unicode_buffer(text)
    size = ctypes.sizeof(data)
    kernel32.GlobalAlloc.restype = wt.HANDLE
    kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [wt.HANDLE]
    kernel32.GlobalUnlock.argtypes = [wt.HANDLE]
    user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
    h = kernel32.GlobalAlloc(0x0002, size)           # GMEM_MOVEABLE
    p = kernel32.GlobalLock(h)
    ctypes.memmove(p, data, size)
    kernel32.GlobalUnlock(h)
    if not _clip_open():
        raise PCError("Буфер обміну зараз зайнятий.")
    try:
        user32.EmptyClipboard()
        user32.SetClipboardData(13, h)
    finally:
        user32.CloseClipboard()
    return "Скопіював у буфер обміну."


def read_clipboard() -> str:
    text = clipboard_get().strip()
    if not text:
        return "У буфері обміну немає тексту."
    return "У буфері: " + (text[:300] + "…" if len(text) > 300 else text)


# ---------------------------------------------------------------------------
# Останнє завантаження
# ---------------------------------------------------------------------------
def open_latest_download(show_folder: bool = False) -> str:
    folder = known_folder("downloads")
    if not folder or not os.path.isdir(folder):
        raise PCError("Не знайшов папку завантажень.")
    files = [e for e in os.scandir(folder) if e.is_file() and not e.name.endswith((".crdownload", ".part", ".tmp"))]
    if not files:
        raise PCError("У завантаженнях порожньо.")
    last = max(files, key=lambda e: e.stat().st_mtime)
    ext = os.path.splitext(last.name)[1].lower()
    if show_folder or ext not in SAFE_EXT:      # програми й скрипти не запускаємо — лише показуємо в папці
        subprocess.Popen(["explorer.exe", "/select,", last.path], creationflags=NO_WINDOW)
        return f"Показую останнє завантаження: {last.name}."
    _open(last.path)
    return f"Відкриваю {last.name}."


HOTKEY_RULES = [   # голосом (нормалізований текст, повністю) → HOTKEYS
    (r"(?:відкрий\s+)?нов\w+\s+вкладк\w*", "new_tab"),
    (r"закрий\s+(?:цю\s+|поточну\s+)?вкладку", "close_tab"),
    (r"(?:поверни|віднови|відкрий)\s+(?:закриту\s+|останню закриту\s+)?вкладку(?:\s+назад)?", "reopen_tab"),
    (r"наступн\w+\s+вкладк\w*|(?:перемкни|переключи)\s+вкладку", "next_tab"),
    (r"попередн\w+\s+вкладк\w*", "prev_tab"),
    (r"(?:онови|обнови|перезавантаж)\s+(?:сторінку|вкладку)", "reload"),
    (r"сторінк\w*\s+назад|назад на сторінці|на попередню сторінку", "back"),
    (r"сторінк\w*\s+вперед", "forward"),
    (r"(?:зроби\s+|розгорни\s+)?на (?:весь|повний) екран|повноекранн\w*(?:\s+режим)?", "fullscreen"),
    (r"(?:перемкни|переключи|зміни)\s+вікно|інше вікно", "switch_window"),
    (r"розгорни(?:\s+це)?\s+вікно", "maximize"),
    (r"згорни(?:\s+це)?\s+вікно", "minimize"),
    (r"скопіюй(?:\s+(?:це|текст|виділене))?", "copy"),
    (r"встав(?:\s+(?:це|текст|скопійоване))?", "paste"),
    (r"виділи\s+(?:все|усе)", "select_all"),
    (r"(?:скасуй|відміни)\s+(?:дію|останню дію)|відміна дії", "undo"),
    (r"збережи(?:\s+(?:це|файл|документ|зміни))?", "save"),
    (r"(?:прокрути|гортай|гортани|скроль|промотай)\w*\s+(?:вниз|нижче|донизу)", "scroll_down"),
    (r"(?:прокрути|гортай|гортани|скроль|промотай)\w*\s+(?:вгору|вверх|вище|догори)", "scroll_up"),
    (r"(?:на|в)\s+(?:самий\s+)?(?:початок|верх)\s+сторінки|в самий верх", "top"),
    (r"(?:в|у)\s+(?:самий\s+)?(?:кінець|низ)\s+сторінки|в самий низ", "bottom"),
    (r"натисни\s+(?:ентер|enter|ввід)", "enter"),
    (r"натисни\s+(?:ескейп|escape|esc|ескейп)", "escape"),
]


def _human(s: int) -> str:
    try:
        import timers
        return timers.human(int(s))
    except Exception:
        return f"{int(s)} секунд"


# ---------------------------------------------------------------------------
# Голосові команди (локальний розбір). t — нормалізований текст (нижній регістр, без апострофів)
# ---------------------------------------------------------------------------
PCW = r"(?:компютер\w*|компа|компу|комп|пк|ноутбук\w*|ноута?|ноуті|ноутом)"
SCREENISH = re.compile(r"\b(погод\w*|прогноз\w*|циферблат\w*|годинник\w*|фото|фотки|фотк[уи]|світлин\w*|аватар\w*|"
                       r"обличч\w*|себе|мордочк\w*|курс|курси|курсу|графік\w*|картк\w*|час)\b")
SOFT_SKIP = re.compile(r"\b(музик\w*|пісн\w*|танц\w*|аватар\w*|нічн\w*|режим\w*|таймер\w*|будильник\w*|нагадуванн\w*|"
                       r"яскрав\w*|світл\w*|звук\w*|себе|обличч\w*|дзвінок|все)\b")
OPEN_RE = re.compile(r"^(?:кубик\s+)?(?:будь ласка\s+)?(відкрий|відкрити|відкривай|відкрий-но|запусти|запустити|"
                     r"запускай|увімкни|включи|покажи|open|run)\s+(.+)$")
CLOSE_RE = re.compile(r"^(?:кубик\s+)?(?:будь ласка\s+)?(закрий|закрити|закривай|вимкни|виключи|вбий|прибий)\s+(.+)$")


def handle(raw: str, t: str, num=None, dur=None, final: bool = False):
    """→ (фраза, настрій, дія) або None. final=False — лише впевнені команди (перед ШІ);
    final=True — ще й «не знайшов…» на «відкрий X» (режим без ШІ)."""
    try:
        return _handle(raw, t, num, dur, final)
    except PCNotFound as e:
        return (str(e), "confused", "pc:notfound") if final else None
    except PCError as e:
        return str(e), "confused", "pc:error"
    except Exception as e:      # WinAPI повернув щось несподіване — скажемо, а не впадемо
        print("Керування ПК:", repr(e), flush=True)
        return f"Не вийшло: {e}", "confused", "pc:error"


def _volume_rule(t: str, num):
    n = num(t) if num else None
    if re.search(r"\b(вимкни|виключи|прибери|заглуши)\s+звук\w*|\bзамуть\w*|\bмут\b|\bбез звуку\b", t):
        return media("mute")
    if re.search(r"\b(увімкни|включи|поверни)\s+звук\w*|\bрозмуть\w*", t):
        return media("unmute")
    if re.search(r"яка (зараз )?гучн\w*|скільки гучн\w*|рівень (звуку|гучн\w*)", t):
        return media("get_volume")
    if re.search(r"\b(гучн\w*|звук\w*)\b", t) and re.search(r"максим|на повну|на всю", t):
        return media("set_volume", 100)
    rel = re.search(r"гучніше|голосніше|громче|тихіше|тише|притиш\w*|зменш\w*|збільш\w*|додай|убав\w*|знизь|підвищ\w*|"
                    r"\b(на|ще)\s+\d+\s*(більше|менше)", t)
    if n is not None and re.search(r"\b(гучн\w*|звук\w*)\b", t) and not rel:
        return media("set_volume", n)
    if re.search(r"гучніше|голосніше|громче|(додай|збільш\w*|підвищ\w*)\s+(звук\w*|гучн\w*)", t):
        return media("volume_up", n or 10)
    if re.search(r"тихіше|тише|притиш\w*|(зменш\w*|убав\w*|знизь)\s+(звук\w*|гучн\w*)", t):
        return media("volume_down", n or 10)
    return None


def _handle(raw: str, t: str, num, dur, final):
    # --- увімкнути екран / «розблокуй» ---
    if re.search(r"\bрозблок\w*", t):
        return wake_screen(unlock=True), "happy", "pc:wake"
    if (re.search(r"\b(увімкни|ввімкни|включи|розбуди|збуди|прокинь\w*)\b.*\b(екран\w*|монітор\w*|дисплей\w*|"
                  r"компютер\w*|комп|пк|ноут\w*)\b", t) or re.fullmatch(r"(прокинься|прокидайся|прокинувся)", t)):
        return wake_screen(), "happy", "pc:wake"
    # --- живлення ---
    if re.search(r"\b(скасуй|скасувати|відміни|відмінити|зупини)\s+(вимкнення|вимикання|перезавантаження|перезапуск)\b"
                 rf"|\bне вимикай\b(?:\s+{PCW})?", t):
        return cancel_power(), "happy", "pc:cancel"
    if re.search(rf"\b{PCW}\b", t):
        delay = 0
        if dur and re.search(r"\bчерез\b", t):
            d = dur(t)
            delay = d[0] if d else 0
        if re.search(r"\b(вимкни|виключи|вируби|вимкнути|виключити|загаси|гаси|вимикай)\b", t):
            return request_power("shutdown", delay), "confused", "pc:ask"
        if re.search(r"\b(перезавантаж\w*|перезапусти\w*|ребут\w*|рестарт\w*)\b", t):
            return request_power("restart", delay), "confused", "pc:ask"
        if re.search(r"\b(при\s?спи|усипи|приспати|присипляй|сон|сну|сплячий|сплячку|засни|засинай)\b", t):
            if delay:                                                         # «приспи компʼютер через годину»
                return _do_power("sleep", delay), "happy", "pc:sleep_later"
            return SLEEP_SAY, "sleep", "pc:sleep_now"                       # справжній сон — одразу після відповіді
        if re.search(r"\b(заблокуй|заблокувати|блокуй|лочни)\b", t):
            return lock(), "happy", "pc:lock"
        if re.search(r"\b(стан|статус|навантаженн\w*|як почувається|як там)\b", t):
            return system_status(), "happy", "pc:status"
    if re.fullmatch(r"(?:будь ласка\s+)?(?:заблокуй|заблокувати|блокуй)(?:\s+(?:екран|мене|все))?", t):
        return lock(), "happy", "pc:lock"
    if re.search(r"\b(вимкни|виключи|погаси|загаси|згаси)\s+(екран\w*|монітор\w*|дисплей\w*)\b", t):
        return "Гашу екран. Скажи «Джарвіс, прокинься» — і ввімкну.", "sleep", "pc:screen_off"

    # --- сторінки налаштувань Windows («налаштування блютуз», «відкрий параметри звуку») ---
    m = re.match(r"^(?:відкрий|покажи|зайди в|перейди в|відкрити)?\s*(?:налаштуванн\w*|параметр\w*)\s+(.+)$", t)
    if m and not re.search(r"годинник", t):
        return open_settings(m.group(1)), "happy", "pc:settings"

    # --- яскравість екрана ноутбука (не годинника) ---
    scr = r"(екран\w*|монітор\w*|ноутбук\w*|ноута|дисплей\w*|дисплея|компа|компютер\w*|пк)"
    if re.search(rf"яскрав\w*\s+{scr}|{scr}\s+(яскравіше|темніше|світліше|тьмяніше)|(яскравіше|темніше|світліше)\s+{scr}", t):
        n = num(t) if num else None
        if re.search(r"максим|на повну", t):
            return screen_brightness(100), "happy", "pc:screen"
        if re.search(r"мінім", t):
            return screen_brightness(5), "happy", "pc:screen"
        if re.search(r"темніше|тьмяніше|зменш|менше", t):
            return screen_brightness(delta=-(n or 20)), "happy", "pc:screen"
        if re.search(r"яскравіше|світліше|збільш|більше", t):
            return screen_brightness(delta=n or 20), "happy", "pc:screen"
        return screen_brightness(n), "happy", "pc:screen"

    # --- буфер обміну, останнє завантаження ---
    if re.search(r"що (в|у) буфері|прочитай буфер|що я скопіював", t):
        return read_clipboard(), "happy", "pc:clipboard"
    if re.search(r"(відкрий|покажи)\s+(мені\s+)?(останн\w+ завантаж\w*|останн\w+ файл\w* (з|у|в) завантаженн\w*|"
                 r"що я (щойно |останнє )?завантажи\w*|останн\w+ скачан\w*)", t):
        return open_latest_download(show_folder=t.startswith("покажи")), "happy", "pc:open"

    # --- гучність і музика ---
    if re.search(r"\b(гучн\w*|звук\w*|гучніше|голосніше|громче|тихіше|тише|притиш\w*|замуть\w*|розмуть\w*|мут)\b", t):
        r = _volume_rule(t, num)
        if r:
            return r, "happy", "pc:volume"
    if (re.search(r"\bпауз\w*\b", t) or re.search(r"\bпродовж\w*\s+(відтворення|музику|відео|пісню|грати)\b", t)
            or re.fullmatch(r"(?:відтвори|грай|плей|play|програвай)(?:\s+(?:далі|музику|відео))?", t)
            or re.search(r"\b(зупини|постав)\s+(музику|відео|пісню|трек)\b", t)):
        return media("play_pause"), "happy", "pc:media"
    if (re.search(r"\b(наступн\w*|далі|скіп\w*|пропусти|перемкни|переключи)\s+(пісн\w*|трек\w*|композиц\w*|відео)\b", t)
            or re.search(r"\b(пісн\w*|трек\w*)\s+(наступн\w*|далі)\b", t)
            or re.fullmatch(r"наступна|наступну|наступний|скіпни|скіп", t)):
        return media("next"), "happy", "pc:media"
    if (re.search(r"\b(попередн\w*|минул\w*|поверни|верни)\s+(пісн\w*|трек\w*|композиц\w*|відео)\b", t)
            or re.fullmatch(r"попередня|попередню|попередній", t)):
        return media("previous"), "happy", "pc:media"

    # --- скріншот ---
    if re.search(r"\b(скр[іи]н\w*|знімок екран\w*|сфоткай екран|сфотографуй екран|screenshot)\b", t) and "папк" not in t:
        if re.search(r"\b(відкрий|покажи|глянь|де)\b", t) and not re.search(r"\b(зроби|зробити|сфоткай|сфотографуй)\b", t):
            return open_last_screenshot(), "happy", "pc:open"
        return screenshot(), "happy", "pc:screenshot"

    # --- вікна, стан системи ---
    if re.search(r"\b(згорни|сховай|мінімізуй|прибери)\w*\s+(все|всі|усі|вікна|всі вікна|усі вікна)\b", t) \
            or re.fullmatch(r"покажи робочий стіл", t):
        return minimize_all(), "happy", "pc:windows"
    if re.fullmatch(r"(?:закрий|закрити)(?:\s+(?:це|поточне|активне))?\s+вікно", t):
        return close_window(), "happy", "pc:close"
    tt = re.sub(r"^(?:кубик\s+)?(?:будь ласка\s+)?", "", t)
    for pat, name in HOTKEY_RULES:
        if re.fullmatch(pat, tt):
            return hotkey(name), "happy", "pc:key"
    if re.search(r"\b(процесор\w*|оперативн\w*|батаре\w*|акумулятор\w*)\b|скільки заряд\w*|рівень заряд\w*", t):
        return system_status(), "happy", "pc:status"

    # --- друк тексту (з оригінального тексту, щоб зберегти регістр і розділові знаки) ---
    m = re.match(r"^\s*(?:кубик[\s,]+)?(?:надрукуй|набери текст|напиши текст|введи текст)\s*[:,—-]?\s+(.+)$",
                 raw.strip(), re.I | re.S)
    if m:
        return type_text(m.group(1)), "happy", "pc:type"

    # --- пошук ---
    yt = (re.match(r"^(?:знайди|пошукай|увімкни|включи|постав|відкрий|запусти|покажи|глянь|подивись)\s+(?:мені\s+)?"
                   r"(?:на|в|у)\s+(?:ютуб\w*|youtube)\s+(.+)$", t)
          or re.match(r"^(?:знайди|пошукай|увімкни|включи|постав|покажи|відкрий|запусти)\s+(?:мені\s+)?(.+?)\s+"
                      r"(?:на|в|у)\s+(?:ютуб\w*|youtube)$", t))
    if yt:
        return search("youtube", yt.group(1)), "happy", "pc:search"
    g = (re.match(r"^(?:знайди|пошукай|загугли|погугли|гугли|шукай)\s+(?:мені\s+)?(?:в|у|на)\s+(?:гуглі|гугл\w*|google|"
                  r"інтернеті|інеті|мережі|браузері)\s+(.+)$", t)
         or re.match(r"^(?:знайди|пошукай|шукай)\s+(?:мені\s+)?(.+?)\s+(?:в|у)\s+(?:гуглі|google|інтернеті|інеті|мережі)$", t)
         or re.match(r"^(?:загугли|погугли|прогугли)\s+(.+)$", t))
    if g:
        return search("google", g.group(1)), "happy", "pc:search"
    m = re.match(r"^(?:знайди|відкрий|покажи)\s+(?:мені\s+)?(папку|теку|файл)\s+(.+)$", t)
    if m:
        kinds = {"file"} if m.group(1) == "файл" else {"folder"}
        return open_many(m.group(2), kinds, threshold=0.75), "happy", "pc:open"

    # --- закрити ---
    m = CLOSE_RE.match(t)
    if m:
        verb, rest = m.groups()
        force = bool(re.search(r"\b(примусово|повністю|зовсім|насильно)\b", rest)) or verb in ("вбий", "прибий")
        rest = re.sub(r"\b(примусово|повністю|зовсім|насильно)\b", " ", rest).strip()
        if not SCREENISH.search(rest) and not (verb in ("вимкни", "виключи") and SOFT_SKIP.search(rest)):
            return close_app(rest, force=force, strict=verb in ("вимкни", "виключи")), "happy", "pc:close"

    # --- відкрити ---
    m = OPEN_RE.match(t)
    if m:
        verb, rest = m.groups()
        kinds, rest = _hint(_clean(rest))
        soft, show = verb in ("увімкни", "включи"), verb == "покажи"
        if not kinds and SCREENISH.search(rest):
            return None                              # «відкрий погоду» — це екран годинника
        if soft and SOFT_SKIP.search(rest):
            return None                              # «увімкни музику», «увімкни нічний режим»
        if not kinds:
            kinds = {"app", "site"} if soft else {"folder", "file"} if show else {"app", "site", "folder", "file"}
        try:
            return open_many(rest, kinds, fuzzy=not soft), "happy", "pc:open"
        except PCNotFound:
            if show or soft:
                return None
            raise
    return None
