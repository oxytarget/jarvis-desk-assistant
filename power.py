"""Стежить за сном/пробудженням Windows і вимкненням/увімкненням екрана.

Невидиме вікно отримує WM_POWERBROADCAST:
  PBT_APMSUSPEND               — ПК засинає (є ~2 с, щоб встигнути щось зробити);
  PBT_APMRESUMEAUTOMATIC/…     — ПК прокинувся;
  GUID_CONSOLE_DISPLAY_STATE   — екран вимкнувся (0) / увімкнувся (1): на ноутбуках із «сучасним
                                 режимом очікування» засинання починається саме з цього.
  WM_WTSSESSION_CHANGE         — Windows заблоковано / розблоковано.

Ще тут: «не давати ПК заснути, поки Джарвіс слухає» (лише від мережі — батарею бережемо) і «увімкнути екран».
Розблокувати Windows програмно неможливо (і не треба: тоді будь-хто міг би це зробити голосом) — але якщо ПК
не засинає, Windows і не блокується: екран гасне, а голос вмикає його одразу на робочий стіл.
"""
from __future__ import annotations

import ctypes
import os
import threading
from ctypes import wintypes as wt

WM_POWERBROADCAST = 0x0218
PBT_APMSUSPEND = 0x0004
PBT_APMRESUMESUSPEND = 0x0007
PBT_APMRESUMEAUTOMATIC = 0x0012
PBT_POWERSETTINGCHANGE = 0x8013
WM_WTSSESSION_CHANGE = 0x02B1
WTS_SESSION_LOCK, WTS_SESSION_UNLOCK = 0x7, 0x8
ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x00000001, 0x00000002

# стан, який бачать інші модулі
display_state = 1          # 0 — екран вимкнено, 1 — увімкнено, 2 — притемнено
locked = False             # Windows заблоковано (Win+L, «заблокуй компʼютер», пробудження зі сну)


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8)]


# {6FE69556-704A-47A0-8F24-C28D936FDA47}
GUID_CONSOLE_DISPLAY_STATE = GUID(0x6FE69556, 0x704A, 0x47A0, (ctypes.c_ubyte * 8)(0x8F, 0x24, 0xC2, 0x8D, 0x93, 0x6F, 0xDA, 0x47))


class POWERBROADCAST_SETTING(ctypes.Structure):
    _fields_ = [("PowerSetting", GUID), ("DataLength", wt.DWORD), ("Data", ctypes.c_ubyte * 4)]


LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR)]


def start(on_sleep, on_wake) -> bool:
    """on_sleep() викликається синхронно (має вкластися в ~1.5 с), on_wake() — у фоні."""
    if os.name != "nt":
        return False
    threading.Thread(target=_run, args=(on_sleep, on_wake), daemon=True, name="power").start()
    return True


def _run(on_sleep, on_wake):
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
    user32.CreateWindowExW.restype = wt.HWND
    user32.RegisterPowerSettingNotification.argtypes = [wt.HANDLE, ctypes.POINTER(GUID), wt.DWORD]
    user32.RegisterPowerSettingNotification.restype = wt.HANDLE
    kernel32.GetModuleHandleW.restype = wt.HMODULE

    state = {"display": None}

    def wake_bg():
        threading.Thread(target=on_wake, daemon=True).start()

    def proc(hwnd, msg, wp, lp):
        if msg == WM_POWERBROADCAST:
            try:
                if wp == PBT_APMSUSPEND:
                    on_sleep()
                elif wp in (PBT_APMRESUMEAUTOMATIC, PBT_APMRESUMESUSPEND):
                    wake_bg()
                elif wp == PBT_POWERSETTINGCHANGE and lp:
                    s = ctypes.cast(lp, ctypes.POINTER(POWERBROADCAST_SETTING)).contents
                    on = s.Data[0]           # 0 — вимкнено, 1 — увімкнено, 2 — притемнено
                    global display_state
                    display_state = on
                    prev, state["display"] = state["display"], on
                    if prev is not None and on != prev:   # перше повідомлення — поточний стан, не зміна
                        if on == 0:
                            on_sleep()
                        elif on == 1:
                            wake_bg()
            except Exception as e:  # обробник не має валити вікно
                print("power:", e, flush=True)
            return 1
        if msg == WM_WTSSESSION_CHANGE:
            global locked
            if wp == WTS_SESSION_LOCK:
                locked = True
            elif wp == WTS_SESSION_UNLOCK:
                locked = False
            return 0
        return user32.DefWindowProcW(hwnd, msg, wp, lp)

    wndproc = WNDPROC(proc)
    hinst = kernel32.GetModuleHandleW(None)
    wc = WNDCLASSW()
    wc.lpfnWndProc = wndproc
    wc.hInstance = hinst
    wc.lpszClassName = "KubikPowerWatcher"
    user32.RegisterClassW(ctypes.byref(wc))
    # звичайне (не message-only) приховане вікно — лише такі отримують WM_POWERBROADCAST
    hwnd = user32.CreateWindowExW(0, "KubikPowerWatcher", "Kubik power", 0, 0, 0, 0, 0, None, None, hinst, None)
    user32.RegisterPowerSettingNotification(hwnd, ctypes.byref(GUID_CONSOLE_DISPLAY_STATE), 0)
    try:                                  # блокування / розблокування Windows
        ctypes.windll.wtsapi32.WTSRegisterSessionNotification(wt.HWND(hwnd), 0)
    except Exception as e:
        print("power: не стежу за блокуванням:", e, flush=True)
    msg = wt.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))


# ---------------------------------------------------------------------------
# Не давати ПК заснути, поки Джарвіс слухає (екран гасне як завжди). Лише від мережі.
# SetThreadExecutionState діє, поки живий потік, що його викликав, — тож тримаємо окремий потік.
# ---------------------------------------------------------------------------
_keep = {"on": False, "thread": None, "event": threading.Event(), "active": False}


class _PowerStatus(ctypes.Structure):
    _fields_ = [("ac", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("pct", ctypes.c_ubyte), ("saver", ctypes.c_ubyte),
                ("left", wt.DWORD), ("full", wt.DWORD)]


def on_ac() -> bool:
    st = _PowerStatus()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st)):
        return True
    return st.ac != 0          # 1 — від мережі, 255 — невідомо (стаціонарний ПК) → вважаємо, що від мережі


def _keep_loop():
    k32 = ctypes.windll.kernel32
    k32.SetThreadExecutionState.restype = wt.DWORD
    k32.SetThreadExecutionState.argtypes = [wt.DWORD]
    while True:
        want = _keep["on"] and on_ac()
        if want != _keep["active"]:
            k32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if want else 0))
            _keep["active"] = want
        _keep["event"].wait(30)
        _keep["event"].clear()


def set_keep_awake(on: bool):
    if os.name != "nt":
        return
    _keep["on"] = bool(on)
    if not _keep["thread"]:
        _keep["thread"] = threading.Thread(target=_keep_loop, daemon=True, name="keep-awake")
        _keep["thread"].start()
    _keep["event"].set()


def keep_awake_active() -> bool:
    return _keep["active"]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("mi", _MOUSEINPUT)]    # MOUSEINPUT — найбільший член обʼєднання: 40 байт


def monitor_off():
    """Згасити екран (ПК не засинає — Джарвіс і далі чує). Будь-який рух миші, клавіша чи «Джарвіс, прокинься» —
    і екран знову світиться. Блокування Windows це не вмикає."""
    if os.name != "nt":
        return
    u32 = ctypes.windll.user32
    u32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    u32.PostMessageW(wt.HWND(0xFFFF), 0x0112, 0xF170, 2)     # HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, «вимкнути»


def wake_display():
    """Увімкнути екран: «потрібен дисплей» + рух мишею на піксель туди й назад (курсор лишається на місці)."""
    if os.name != "nt":
        return
    k32, u32 = ctypes.windll.kernel32, ctypes.windll.user32
    k32.SetThreadExecutionState(ES_DISPLAY_REQUIRED)
    inputs = (_INPUT * 2)(_INPUT(0, _MOUSEINPUT(1, 0, 0, 0x0001, 0, 0)), _INPUT(0, _MOUSEINPUT(-1, 0, 0, 0x0001, 0, 0)))
    u32.SendInput(2, inputs, ctypes.sizeof(_INPUT))
