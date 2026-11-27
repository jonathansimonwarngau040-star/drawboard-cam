"""
Drawboard-Kamera – PC-Teil (Windows)

Holt neue Fotos aus dem TUHH-Cloud-Ordner "DrawboardCam" ab und
  • legt sie IMMER in die Zwischenablage,
  • drückt zusätzlich Strg+V, aber NUR wenn Drawboard gerade das aktive Fenster ist.

Stifttaste (hinten, z. B. ASUS Pen 2) – nur solange Drawboard läuft, in den Einstellungen abschaltbar:
  • 1× drücken   → neue Seite in Drawboard (eingelernter Ablauf wird nachgespielt)
  • lang drücken → Bildschirmausschnitt mit dem Stift aufziehen → eigene Ablage (nicht Strg+C/V)
  • 2× drücken   → letzten Ausschnitt in Drawboard einfügen (Zwischenablage wird danach wiederhergestellt)

Sicherheit für Drawboard:
  • Eigenständiges Programm, greift nie in den Drawboard-Prozess ein (keine DLLs, nichts im Drawboard-Prozess).
  • Der Tastatur-Hook für die Stifttaste läuft nur in diesem Programm und nur, solange Drawboard offen ist.
  • Läuft mit niedriger Priorität.
  • Fügt nur ein, wenn gerade keine Maus-/Stift-Taste und keine Strg/Shift/Alt/Win-Taste gedrückt ist.
  • Stürzt das Programm ab, passiert in Drawboard nichts.
"""

import base64
import ctypes
import ctypes.wintypes as wt
import email.utils
import io
import json
import logging
import os
import queue
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import tkinter as tk
import winreg
from tkinter import font as tkfont
from tkinter import ttk
import xml.etree.ElementTree as ET
from logging.handlers import RotatingFileHandler

import pystray
from PIL import Image, ImageDraw, ImageEnhance, ImageGrab, ImageOps, ImageTk

APP = "DrawboardCam"
TITLE = "Drawboard-Kamera"
SERVER = "https://cloud.tuhh.de"
FOLDER = "DrawboardCam"
UA = "DrawboardCam (Windows)"
STALE_SECONDS = 10 * 60          # ältere Fotos werden nicht mehr eingefügt (nur aus der Cloud entfernt)
POLL_DRAWBOARD_OPEN = 2.0        # Sekunden
POLL_DRAWBOARD_CLOSED = 4.0
CLIP_RESTORE_DELAY = 2.0         # so lange bleibt ein Ausschnitt nach Strg+V in der Zwischenablage
SNIPS_KEEP = 30                  # so viele Ausschnitte werden im Ordner aufgehoben

CFG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP)
CFG_FILE = os.path.join(CFG_DIR, "config.json")
os.makedirs(CFG_DIR, exist_ok=True)
_cfg_lock = threading.Lock()


def read_cfg() -> dict:
    with _cfg_lock:
        try:
            with open(CFG_FILE, encoding="utf-8") as f:
                return json.load(f)
        except (FileNotFoundError, ValueError):
            return {}


def write_cfg(**changes):
    with _cfg_lock:
        try:
            with open(CFG_FILE, encoding="utf-8") as f:
                c = json.load(f)
        except (FileNotFoundError, ValueError):
            c = {}
        c.update(changes)
        tmp = CFG_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(c, f, indent=2)
        os.replace(tmp, CFG_FILE)


# Modus: "auto" = Zwischenablage + in Drawboard einfügen, "clipboard" = nur Zwischenablage, "off" = aus
MODES = {"auto": "Automatisch in Drawboard einfügen",
         "clipboard": "Nur in die Zwischenablage",
         "off": "Aus (keine Fotos abholen)"}

log = logging.getLogger(APP)
log.setLevel(logging.INFO)
_h = RotatingFileHandler(os.path.join(CFG_DIR, "log.txt"), maxBytes=500_000, backupCount=1, encoding="utf-8")
_h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
log.addHandler(_h)

# ---------------------------------------------------------------- Windows-API

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)

HGLOBAL = ctypes.c_void_p
WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

user32.GetForegroundWindow.restype = wt.HWND
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowThreadProcessId.restype = wt.DWORD
user32.EnumChildWindows.argtypes = [wt.HWND, WNDENUMPROC, wt.LPARAM]
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.keybd_event.argtypes = [wt.BYTE, wt.BYTE, wt.DWORD, ctypes.c_size_t]
user32.OpenClipboard.argtypes = [wt.HWND]
user32.OpenClipboard.restype = wt.BOOL
user32.CloseClipboard.restype = wt.BOOL
user32.EmptyClipboard.restype = wt.BOOL
user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
user32.SetClipboardData.restype = wt.HANDLE
user32.RegisterClipboardFormatW.argtypes = [wt.LPCWSTR]
user32.RegisterClipboardFormatW.restype = wt.UINT

kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
kernel32.QueryFullProcessImageNameW.restype = wt.BOOL
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = HGLOBAL
kernel32.GlobalLock.argtypes = [HGLOBAL]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [HGLOBAL]
kernel32.GlobalFree.argtypes = [HGLOBAL]
kernel32.GlobalFree.restype = HGLOBAL
kernel32.LocalFree.argtypes = [ctypes.c_void_p]
kernel32.GetCurrentProcess.restype = wt.HANDLE
kernel32.SetPriorityClass.argtypes = [wt.HANDLE, wt.DWORD]
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
kernel32.CreateMutexW.restype = wt.HANDLE
kernel32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
kernel32.CreateToolhelp32Snapshot.restype = wt.HANDLE


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD), ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", ctypes.c_long), ("dwFlags", wt.DWORD), ("szExeFile", ctypes.c_wchar * 260),
    ]


kernel32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


crypt32.CryptProtectData.argtypes = [ctypes.POINTER(DATA_BLOB), wt.LPCWSTR, ctypes.POINTER(DATA_BLOB),
                                     ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(DATA_BLOB)]
crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.POINTER(DATA_BLOB),
                                       ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(DATA_BLOB)]

ULONG_PTR = ctypes.c_size_t


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wt.UINT
user32.MapVirtualKeyW.argtypes = [wt.UINT, wt.UINT]
user32.MapVirtualKeyW.restype = wt.UINT
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR]
kernel32.CreateEventW.restype = wt.HANDLE
kernel32.SetEvent.argtypes = [wt.HANDLE]
kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
kernel32.WaitForSingleObject.restype = wt.DWORD

INVALID_HANDLE = wt.HANDLE(-1).value
MY_PID = os.getpid()
INJECT_MARK = 0x44424357  # kennzeichnet unsere eigenen simulierten Eingaben (werden vom Hook ignoriert)

LRESULT = wt.LPARAM
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wt.DWORD), ("scanCode", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wt.POINT), ("mouseData", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]


user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD]
user32.SetWindowsHookExW.restype = wt.HHOOK
user32.UnhookWindowsHookEx.argtypes = [wt.HHOOK]
user32.CallNextHookEx.argtypes = [wt.HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.MsgWaitForMultipleObjects.argtypes = [wt.DWORD, ctypes.c_void_p, wt.BOOL, wt.DWORD, wt.DWORD]
user32.MsgWaitForMultipleObjects.restype = wt.DWORD
user32.PeekMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.WindowFromPoint.argtypes = [wt.POINT]
user32.WindowFromPoint.restype = wt.HWND
user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
user32.GetAncestor.restype = wt.HWND
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.MonitorFromPoint.argtypes = [wt.POINT, wt.DWORD]
user32.MonitorFromPoint.restype = wt.HMONITOR
user32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(MONITORINFO)]
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.IsWindow.argtypes = [wt.HWND]
user32.GetClipboardSequenceNumber.restype = wt.DWORD
user32.EnumClipboardFormats.argtypes = [wt.UINT]
user32.EnumClipboardFormats.restype = wt.UINT
user32.GetClipboardData.argtypes = [wt.UINT]
user32.GetClipboardData.restype = wt.HANDLE
kernel32.GlobalSize.argtypes = [HGLOBAL]
kernel32.GlobalSize.restype = ctypes.c_size_t
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.GetModuleHandleW.restype = wt.HMODULE
kernel32.WaitForMultipleObjects.argtypes = [wt.DWORD, ctypes.POINTER(wt.HANDLE), wt.BOOL, wt.DWORD]
kernel32.WaitForMultipleObjects.restype = wt.DWORD


def window_title(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def _dpapi(data: bytes, protect: bool) -> bytes:
    """Windows-Verschlüsselung an dein Benutzerkonto gebunden (App-Passwort liegt nie im Klartext)."""
    buf = ctypes.create_string_buffer(data, len(data))
    inp = DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = DATA_BLOB()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if not fn(ctypes.byref(inp), None, None, None, None, 0, ctypes.byref(out)):
        raise OSError("DPAPI fehlgeschlagen")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def exe_of_pid(pid: int) -> str:
    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = wt.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        kernel32.CloseHandle(h)


_OWN_EXE = os.path.basename(sys.executable).lower()


def is_drawboard_exe(name: str) -> bool:
    """Drawboard selbst – aber nicht dieses Programm (DrawboardKamera.exe läuft als zwei Prozesse)."""
    name = name.lower()
    return "drawboard" in name and "drawboardkamera" not in name and name != _OWN_EXE


def window_pid_exe(hwnd):
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value, exe_of_pid(pid.value)


def is_drawboard_window(hwnd) -> bool:
    """Prüft am Prozessnamen (nicht am Fenstertitel – sonst würde z. B. ein Browser-Tab 'drawboard-cam' zählen)."""
    if not hwnd:
        return False
    pid, exe = window_pid_exe(hwnd)
    if pid == MY_PID:
        return False
    if is_drawboard_exe(exe):
        return True
    if exe == "applicationframehost.exe":  # Store-Apps stecken in einem Rahmenfenster
        if "drawboard" in window_title(hwnd).lower():
            return True
        found = [False]

        def cb(child, _lp):
            cpid, cexe = window_pid_exe(child)
            if cpid != pid and is_drawboard_exe(cexe):
                found[0] = True
                return False
            return True

        user32.EnumChildWindows(hwnd, WNDENUMPROC(cb), 0)
        return found[0]
    return False


def drawboard_is_foreground() -> bool:
    return is_drawboard_window(user32.GetForegroundWindow())


def foreground_info() -> str:
    """Für die Diagnose: welches Programm ist gerade vorne und wird es als Drawboard erkannt?"""
    hwnd = user32.GetForegroundWindow()
    _, exe = window_pid_exe(hwnd)
    return f"{exe or '?'} – „{window_title(hwnd)[:50]}“ – Drawboard: {'JA' if is_drawboard_window(hwnd) else 'nein'}"


def drawboard_pids() -> list:
    snap = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == INVALID_HANDLE:
        return []
    out = []
    try:
        e = PROCESSENTRY32W()
        e.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            if is_drawboard_exe(e.szExeFile) and e.th32ProcessID != MY_PID:
                out.append(e.th32ProcessID)
            ok = kernel32.Process32NextW(snap, ctypes.byref(e))
        return out
    finally:
        kernel32.CloseHandle(snap)


def drawboard_is_running() -> bool:
    return bool(drawboard_pids())


def window_rect(hwnd):
    r = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def cursor_pos():
    pt = wt.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def monitor_rect_at(x, y):
    """Bildschirm (physische Pixel), auf dem der Punkt liegt."""
    mon = user32.MonitorFromPoint(wt.POINT(x, y), 2)  # MONITOR_DEFAULTTONEAREST
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    user32.GetMonitorInfoW(mon, ctypes.byref(mi))
    r = mi.rcMonitor
    return r.left, r.top, r.right, r.bottom


def _open_clipboard():
    for _ in range(40):
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.05)
    return False


def _clipboard_put(items):
    """items = [(format, bytes)] – Zwischenablage muss offen und geleert sein."""
    for fmt, data in items:
        h = kernel32.GlobalAlloc(0x0002, max(1, len(data)))  # GMEM_MOVEABLE
        if not h:
            raise MemoryError("GlobalAlloc")
        p = kernel32.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        kernel32.GlobalUnlock(h)
        if not user32.SetClipboardData(fmt, h):
            kernel32.GlobalFree(h)
            raise OSError(f"SetClipboardData {fmt}")


def set_clipboard(dib: bytes, png: bytes):
    fmt_png = user32.RegisterClipboardFormatW("PNG")
    if not _open_clipboard():
        raise OSError("Zwischenablage ist gerade von einem anderen Programm belegt")
    try:
        user32.EmptyClipboard()
        _clipboard_put(((8, dib), (fmt_png, png)))  # 8 = CF_DIB
    finally:
        user32.CloseClipboard()


# Formate mit GDI-/Sonder-Handles lassen sich nicht als Speicherblock kopieren (Windows erzeugt
# CF_BITMAP ohnehin automatisch aus CF_DIB).
_CLIP_SKIP = {2, 3, 9, 14, 0x80, 0x82, 0x83, 0x8E}


def clipboard_snapshot():
    """Inhalt der Windows-Zwischenablage sichern, damit Strg+C/Strg+V unberührt bleiben.
    Gibt [(format, bytes)] zurück (leer = Zwischenablage war leer) oder None, wenn nicht lesbar."""
    if not _open_clipboard():
        return None
    items, total, fmt = [], 0, 0
    try:
        while True:
            fmt = user32.EnumClipboardFormats(fmt)
            if not fmt:
                break
            if fmt in _CLIP_SKIP or 0x200 <= fmt <= 0x3FF:
                continue
            h = user32.GetClipboardData(fmt)
            if not h:
                continue
            size = kernel32.GlobalSize(h)
            if not size or total + size > 256 * 1024 * 1024:
                continue
            p = kernel32.GlobalLock(h)
            if not p:
                continue
            try:
                items.append((fmt, ctypes.string_at(p, size)))
                total += size
            finally:
                kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()
    return items


def clipboard_restore(items) -> bool:
    if not _open_clipboard():
        return False
    try:
        user32.EmptyClipboard()
        for item in items:
            try:
                _clipboard_put((item,))
            except OSError:
                pass  # einzelnes Format nicht wiederherstellbar – Rest trotzdem
        return True
    finally:
        user32.CloseClipboard()


_KEYS_THAT_MUST_BE_UP = (0x01, 0x02, 0x04, 0x05, 0x06,   # Maustasten (Stift-Kontakt meldet sich als linke Taste)
                         0x10, 0x11, 0x12, 0x5B, 0x5C)   # Shift, Strg, Alt, Win


def inputs_idle() -> bool:
    return all(not (user32.GetAsyncKeyState(k) & 0x8000) for k in _KEYS_THAT_MUST_BE_UP)


def _key(vk: int, up: bool, ext: bool = False) -> INPUT:
    # Mit echtem Scancode – Store-/moderne Apps wie Drawboard ignorieren Tastendrücke ohne Scancode oft.
    scan = user32.MapVirtualKeyW(vk, 0)  # MAPVK_VK_TO_VSC
    inp = INPUT()
    inp.type = 1  # INPUT_KEYBOARD
    inp.u.ki = KEYBDINPUT(vk, scan, (0x0002 if up else 0) | (0x0001 if ext else 0), 0, INJECT_MARK)
    return inp


def _send(inp: INPUT):
    if user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) != 1:
        log.warning("SendInput blockiert (Fehler %s)", ctypes.get_last_error())


def send_combo(vk: int, mods=(), ext=False):
    seq = [(m, False, False) for m in mods] + [(vk, False, ext), (vk, True, ext)] + \
          [(m, True, False) for m in reversed(list(mods))]
    for k, up, e in seq:
        _send(_key(k, up, e))
        time.sleep(0.03)


def send_ctrl_v():
    send_combo(0x56, (0x11,))  # Strg+V


def click_at(x, y, right=False):
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.05)
    for flag in ((0x0008, 0x0010) if right else (0x0002, 0x0004)):  # RIGHT/LEFT DOWN, UP
        inp = INPUT()
        inp.type = 0  # INPUT_MOUSE
        inp.u.mi = MOUSEINPUT(0, 0, 0, flag, 0, INJECT_MARK)
        _send(inp)
        time.sleep(0.04)


def release_win_without_start_menu(win_vk: int):
    """Wir haben Win+F20 usw. abgefangen und das Loslassen von Win zurückgehalten. Jetzt Win loslassen,
    vorher eine unbelegte Taste (0xE8) senden – sonst öffnet Windows das Startmenü."""
    _send(_key(0xE8, False))
    _send(_key(0xE8, True))
    _send(_key(win_vk, True, ext=True))


def wait_drawboard_idle(timeout=3.0):
    """Wartet, bis Drawboard vorne ist und keine Taste/Stift gedrückt wird. Gibt das Fenster zurück oder None."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        hwnd = user32.GetForegroundWindow()
        if not is_drawboard_window(hwnd):
            return None
        if inputs_idle():
            time.sleep(0.15)
            if inputs_idle() and user32.GetForegroundWindow() == hwnd:
                return hwnd
        time.sleep(0.05)
    return None


def paste_into_drawboard():
    """Strg+V nur, wenn Drawboard vorne ist und du gerade nichts drückst. Max. 5 s warten.
    Gibt (eingefügt?, Grund) zurück."""
    deadline = time.time() + 5
    while time.time() < deadline:
        hwnd = user32.GetForegroundWindow()
        if not is_drawboard_window(hwnd):
            return False, "Drawboard nicht im Vordergrund (" + foreground_info() + ")"
        if inputs_idle():
            time.sleep(0.15)
            if inputs_idle() and user32.GetForegroundWindow() == hwnd:
                send_ctrl_v()
                return True, "Strg+V gesendet"
        time.sleep(0.1)
    return False, "Taste/Stift war die ganze Zeit gedrückt"


# ---------------------------------------------------------------- Cloud (Nextcloud / WebDAV)

def http(method, url, data=None, headers=None, auth=None, timeout=30):
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("User-Agent", UA)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    if auth:
        token = base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode()
        req.add_header("Authorization", "Basic " + token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class Cloud:
    def __init__(self):
        self.server = self.login_name = self.user_id = self.password = None
        self.load()

    # --- Speichern / Laden
    def load(self):
        c = read_cfg()
        if not c.get("appPassword"):
            return
        try:
            self.server, self.login_name, self.user_id = c["server"], c["loginName"], c["userId"]
            self.password = _dpapi(base64.b64decode(c["appPassword"]), protect=False).decode()
        except Exception as e:
            log.warning("Konfiguration unlesbar: %s", e)

    def save(self):
        write_cfg(server=self.server, loginName=self.login_name, userId=self.user_id,
                  appPassword=base64.b64encode(_dpapi(self.password.encode(), protect=True)).decode())

    def logout(self):
        self.server = self.login_name = self.user_id = self.password = None
        write_cfg(server=None, loginName=None, userId=None, appPassword=None)
    @property
    def ok(self):
        return bool(self.server and self.password and self.user_id)

    @property
    def auth(self):
        return (self.login_name, self.password)

    @property
    def folder_url(self):
        return f"{self.server}/remote.php/dav/files/{urllib.parse.quote(self.user_id)}/{FOLDER}/"

    # --- Login Flow v2 (TUHH-Login im Browser, App-Passwort kommt automatisch)
    def login(self, status_cb):
        st, body = http("POST", f"{SERVER}/index.php/login/v2", data=b"")
        if st != 200:
            raise RuntimeError(f"Cloud antwortet mit {st}")
        j = json.loads(body)
        webbrowser.open(j["login"])
        status_cb("Bitte im Browser bei der TUHH-Cloud anmelden …")
        endpoint, token = j["poll"]["endpoint"], j["poll"]["token"]
        for _ in range(600):  # max. 20 min
            time.sleep(2)
            st, body = http("POST", endpoint, data=urllib.parse.urlencode({"token": token}).encode(),
                            headers={"Content-Type": "application/x-www-form-urlencoded"})
            if st == 200:
                r = json.loads(body)
                self.server, self.login_name, self.password = r["server"].rstrip("/"), r["loginName"], r["appPassword"]
                st, body = http("GET", f"{self.server}/ocs/v1.php/cloud/user?format=json",
                                headers={"OCS-APIRequest": "true"}, auth=self.auth)
                if st != 200:
                    raise RuntimeError(f"Benutzerdaten nicht lesbar ({st})")
                self.user_id = json.loads(body)["ocs"]["data"]["id"]
                self.ensure_folder()
                self.save()
                log.info("Mit Cloud verbunden als %s", self.login_name)
                return
        raise RuntimeError("Zeit für die Anmeldung abgelaufen")

    def ensure_folder(self):
        st, _ = http("MKCOL", self.folder_url, auth=self.auth)
        if st not in (201, 405):
            raise RuntimeError(f"Ordner {FOLDER} konnte nicht angelegt werden ({st})")

    def list_photos(self):
        """[(name, url, alter_in_sekunden)] aller Bilder im Ordner."""
        body = (b'<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop>'
                b'<d:getlastmodified/><d:resourcetype/></d:prop></d:propfind>')
        st, data = http("PROPFIND", self.folder_url, data=body, auth=self.auth,
                        headers={"Depth": "1", "Content-Type": "application/xml"})
        if st == 404:
            self.ensure_folder()
            return []
        if st == 401:
            raise PermissionError("Cloud-Login ungültig")
        if st != 207:
            raise RuntimeError(f"PROPFIND {st}")
        out = []
        now = time.time()
        for resp in ET.fromstring(data).findall("{DAV:}response"):
            if resp.find(".//{DAV:}collection") is not None:
                continue
            href = resp.findtext("{DAV:}href") or ""
            name = urllib.parse.unquote(href.rstrip("/").rsplit("/", 1)[-1])
            if not name.lower().endswith((".jpg", ".jpeg", ".png")):
                continue
            lm = resp.findtext(".//{DAV:}getlastmodified")
            try:
                age = now - email.utils.parsedate_to_datetime(lm).timestamp()
            except Exception:
                age = 0
            out.append((name, urllib.parse.urljoin(self.server + "/", href), age))
        out.sort()
        return out

    def download(self, url) -> bytes:
        st, data = http("GET", url, auth=self.auth, timeout=120)
        if st != 200:
            raise RuntimeError(f"Download {st}")
        return data

    def delete(self, url):
        http("DELETE", url, auth=self.auth)


# ---------------------------------------------------------------- Hauptlogik

def image_to_clipboard_formats(data: bytes):
    img = Image.open(io.BytesIO(data))
    img = ImageOps.exif_transpose(img).convert("RGB")  # Handy-Drehung anwenden
    bmp = io.BytesIO()
    img.save(bmp, "BMP")
    png = io.BytesIO()
    img.save(png, "PNG", compress_level=1)
    return bmp.getvalue()[14:], png.getvalue()  # DIB = BMP ohne 14-Byte-Dateikopf




def make_test_image() -> bytes:
    im = Image.new("RGB", (800, 300), "white")
    d = ImageDraw.Draw(im)
    d.rectangle((4, 4, 795, 295), outline=(21, 101, 192), width=8)
    d.text((40, 120), f"Test Drawboard-Kamera  {time.strftime('%H:%M:%S')}", fill=(21, 101, 192))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


class Worker:
    def __init__(self, cloud: Cloud):
        self.cloud = cloud
        self.mode = read_cfg().get("mode", "auto")
        if self.mode not in MODES:
            self.mode = "auto"
        self.stop = threading.Event()
        self.status = "Startet …"
        self.events = []          # letzte Ereignisse fürs Fenster
        self.icon = None
        self.seen = set()
        self.login_lock = threading.Lock()

    def set_mode(self, mode):
        if mode in MODES and mode != self.mode:
            self.mode = mode
            write_cfg(mode=mode)
            self.event("Modus: " + MODES[mode])
            self.set_status(MODES[mode] if mode != "off" else "Aus")

    def set_status(self, s):
        if s != self.status:
            log.info(s)
        self.status = s
        if self.icon:
            try:
                self.icon.title = f"{TITLE}: {s}"[:127]
            except Exception:
                pass

    def event(self, s):
        log.info(s)
        self.events.insert(0, time.strftime("%H:%M:%S  ") + s)
        del self.events[12:]

    def notify(self, msg):
        try:
            if self.icon:
                self.icon.notify(msg, TITLE)
        except Exception:
            pass

    def start_login(self):
        if not self.login_lock.acquire(blocking=False):
            return

        def run():
            try:
                self.cloud.login(self.set_status)
                self.set_status("Verbunden – wartet auf Fotos")
                self.event("Mit TUHH-Cloud verbunden")
                self.notify("Mit der TUHH-Cloud verbunden.")
            except Exception as e:
                log.exception("Login")
                self.set_status(f"Anmeldung fehlgeschlagen: {e}")
            finally:
                self.login_lock.release()

        threading.Thread(target=run, daemon=True).start()

    def deliver(self, img_bytes: bytes, name: str):
        dib, png = image_to_clipboard_formats(img_bytes)
        set_clipboard(dib, png)
        if self.mode == "auto":
            pasted, why = paste_into_drawboard()
        else:
            pasted, why = False, "Modus „Nur Zwischenablage“"
        msg = ("In Drawboard eingefügt: " if pasted else "In Zwischenablage: ") + name
        self.event(f"{msg}  ({why})")
        self.set_status(msg)

    def paste_private(self, png: bytes, name: str):
        """Bild aus der eigenen Ablage in Drawboard einfügen, ohne die Windows-Zwischenablage zu verändern:
        sichern → Bild rein → Strg+V → nach kurzer Zeit alten Inhalt zurück (nur wenn sich inzwischen nichts geändert hat)."""
        saved = clipboard_snapshot()
        dib, png_data = image_to_clipboard_formats(png)
        set_clipboard(dib, png_data)
        seq = user32.GetClipboardSequenceNumber()
        try:
            pasted, why = paste_into_drawboard()
        finally:
            if saved is not None:
                time.sleep(CLIP_RESTORE_DELAY)  # Drawboard liest die Zwischenablage erst nach Strg+V
                if user32.GetClipboardSequenceNumber() == seq:
                    clipboard_restore(saved)
                else:
                    log.info("Zwischenablage inzwischen geändert – nicht zurückgesetzt")
        self.event(("Ausschnitt eingefügt: " if pasted else "Ausschnitt NICHT eingefügt: ") + f"{name}  ({why})")

    def handle(self, name, url, age):
        if age > STALE_SECONDS:
            self.event(f"Altes Foto {name} ({age / 60:.0f} min) – nicht eingefügt, aus Cloud entfernt")
            self.cloud.delete(url)
            return
        data = self.cloud.download(url)
        try:
            self.deliver(data, name)
        finally:
            self.cloud.delete(url)  # Original bleibt auf dem Handy

    def test_paste(self):
        def run():
            for i in (3, 2, 1):
                self.set_status(f"Test: Jetzt zu Drawboard wechseln … {i}")
                time.sleep(1)
            try:
                self.deliver(make_test_image(), "Testbild")
            except Exception as e:
                log.exception("Test")
                self.set_status(f"Test fehlgeschlagen: {e}")
        threading.Thread(target=run, daemon=True).start()

    def loop(self):
        backoff = 0
        while not self.stop.is_set():
            interval = POLL_DRAWBOARD_CLOSED
            try:
                if self.mode == "off":
                    self.set_status("Aus")
                    interval = 1.0
                elif not self.cloud.ok:
                    self.set_status("Nicht mit Cloud verbunden")
                    interval = 1.0
                else:
                    interval = POLL_DRAWBOARD_OPEN if drawboard_is_running() else POLL_DRAWBOARD_CLOSED
                    for name, url, age in self.cloud.list_photos():
                        if name in self.seen:
                            continue
                        self.seen.add(name)
                        try:
                            self.handle(name, url, age)
                        except Exception as e:
                            log.exception("Foto %s", name)
                            self.event(f"Fehler bei {name}: {e}")
                            self.set_status(f"Fehler bei {name}: {e}")
                    if self.status.startswith(("Startet", "Nicht mit", "Aus", "Keine Verbindung", "Cloud-Login")):
                        self.set_status("Verbunden – wartet auf Fotos")
                backoff = 0
            except PermissionError:
                self.set_status("Cloud-Login ungültig – bitte neu verbinden")
                backoff = min(backoff + 10, 60)
            except Exception as e:
                log.warning("Abfrage fehlgeschlagen: %s", e)
                self.set_status("Keine Verbindung zur Cloud – versuche weiter")
                backoff = min(backoff + 5, 30)
            self.stop.wait(interval + backoff)


# ---------------------------------------------------------------- Eigene Ablage für Bildschirmausschnitte

SNIP_DIR = os.path.join(CFG_DIR, "Ausschnitte")


class SnipStore:
    """Eigene „Zwischenablage“ nur für Ausschnitte – liegt als PNG im Ordner, nicht in der Windows-Zwischenablage."""

    def __init__(self):
        os.makedirs(SNIP_DIR, exist_ok=True)
        self.lock = threading.Lock()
        self.version = 0

    def _files(self):
        try:
            return sorted(f for f in os.listdir(SNIP_DIR) if f.lower().endswith(".png"))
        except OSError:
            return []

    def add(self, img: Image.Image) -> str:
        with self.lock:
            name = time.strftime("ausschnitt_%Y%m%d_%H%M%S") + f"_{int(time.time() * 1000) % 1000:03d}.png"
            path = os.path.join(SNIP_DIR, name)
            img.save(path, "PNG", compress_level=1)
            for old in self._files()[:-SNIPS_KEEP]:
                try:
                    os.remove(os.path.join(SNIP_DIR, old))
                except OSError:
                    pass
            self.version += 1
            return name

    def latest(self):
        """(name, png-bytes) des letzten Ausschnitts oder None."""
        with self.lock:
            files = self._files()
            if not files:
                return None
            with open(os.path.join(SNIP_DIR, files[-1]), "rb") as f:
                return files[-1], f.read()


# ---------------------------------------------------------------- UI Automation (Knöpfe in Drawboard finden)

CT_NAMES = {50000: "Knopf", 50002: "Kästchen", 50005: "Link", 50007: "Listeneintrag", 50011: "Menüpunkt",
            50013: "Option", 50019: "Reiter", 50024: "Eintrag", 50031: "Knopf"}
CLICKABLE = set(CT_NAMES)
INVOKABLE = {50000, 50005, 50011, 50031}  # Button, Hyperlink, MenuItem, SplitButton


class Uia:
    """Windows UI Automation in einem eigenen Thread. Nur lesen + „Knopf drücken“ wie ein Screenreader –
    kein Eingriff in den Drawboard-Prozess. Fehlt es, wird auf Klick an der gemerkten Stelle zurückgegriffen."""

    def __init__(self):
        self.jobs = queue.Queue()
        self.ready = threading.Event()
        self.uia = self.mod = None
        self.error = None
        threading.Thread(target=self._run, name="UIA", daemon=True).start()

    @property
    def ok(self):
        return self.uia is not None

    def _run(self):
        try:
            sys.coinit_flags = 0  # COINIT_MULTITHREADED – von Microsoft für UI-Automation-Clients empfohlen
            import comtypes
            import comtypes.client
            try:
                comtypes.CoInitializeEx(0)
            except OSError:
                pass
            self.mod = comtypes.client.GetModule("UIAutomationCore.dll")
            self.uia = comtypes.client.CreateObject(self.mod.CUIAutomation, interface=self.mod.IUIAutomation)
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
            log.warning("UI Automation nicht verfügbar: %s", self.error)
        finally:
            self.ready.set()
        while True:
            fn, args, box = self.jobs.get()
            try:
                res = fn(*args)
            except Exception as e:
                log.exception("UIA-Auftrag")
                res = e
            if box is not None:
                box.put(res)

    def call(self, fn, *args, timeout=10):
        box = queue.Queue(maxsize=1)
        self.jobs.put((fn, args, box))
        try:
            res = box.get(timeout=timeout)
        except queue.Empty:
            return None
        if isinstance(res, Exception):
            raise res
        return res

    # --- ab hier nur im UIA-Thread aufrufen
    def _data(self, el):
        r = el.CurrentBoundingRectangle
        return {"name": (el.CurrentName or "")[:120], "aid": (el.CurrentAutomationId or "")[:120],
                "ctype": int(el.CurrentControlType), "cls": (el.CurrentClassName or "")[:80],
                "rect": (r.left, r.top, r.right, r.bottom)}

    def info_at(self, x, y):
        if not self.ok:
            return None
        el = self.uia.ElementFromPoint(getattr(self.mod, "tagPOINT", wt.POINT)(x, y))
        if not el:
            return None
        best = el
        if int(el.CurrentControlType) not in CLICKABLE:  # z. B. Text in einem Knopf → den Knopf nehmen
            walker, p = self.uia.ControlViewWalker, el
            for _ in range(4):
                try:
                    p = walker.GetParentElement(p)
                except Exception:
                    break
                if not p:
                    break
                if int(p.CurrentControlType) in CLICKABLE:
                    best = p
                    break
        return self._data(best)

    def _roots(self, hwnd):
        u, roots = self.uia, []
        try:
            roots.append(u.ElementFromHandle(hwnd))
        except Exception:
            pass
        try:  # Menüs/Popups können eigene Fenster sein
            desk = u.GetRootElement()
            for pid in drawboard_pids():
                arr = desk.FindAll(2, u.CreatePropertyCondition(30002, pid))  # Children, ProcessId
                for i in range(arr.Length):
                    roots.append(arr.GetElement(i))
        except Exception:
            pass
        return roots

    @staticmethod
    def findable(step):
        return bool(step.get("ctype")) and bool(step.get("aid") or (step.get("name") and step["ctype"] in CLICKABLE))

    def _find(self, step, roots):
        u = self.uia
        c = (u.CreatePropertyCondition(30011, step["aid"]) if step.get("aid")       # AutomationId
             else u.CreatePropertyCondition(30005, step["name"]))                   # Name
        c = u.CreateAndCondition(c, u.CreatePropertyCondition(30003, int(step["ctype"])))  # ControlType
        for root in roots:
            try:
                el = root.FindFirst(4, c)  # Descendants
                if not el:
                    continue
                r = el.CurrentBoundingRectangle
                if r.right > r.left and r.bottom > r.top and not el.CurrentIsOffscreen:
                    return el
            except Exception:
                continue
        return None

    def _invoke(self, el):
        pat = el.GetCurrentPattern(10000)  # InvokePattern
        if not pat:
            return False
        pat.QueryInterface(self.mod.IUIAutomationInvokePattern).Invoke()
        return True

    def replay(self, steps):
        """Eingelernten Ablauf in Drawboard nachspielen. Gibt (ok, Text) zurück."""
        if not wait_drawboard_idle(3.0):
            return False, "Drawboard nicht vorne oder Taste/Stift gedrückt"
        start = cursor_pos()
        try:
            for i, st in enumerate(steps):
                if i:
                    time.sleep(min(max(float(st.get("gap", 0.4)), 0.25), 1.5))
                fg = user32.GetForegroundWindow()
                if not is_drawboard_window(fg):
                    return False, f"abgebrochen bei Schritt {i + 1}: Drawboard nicht mehr vorne"
                if st["type"] == "key":
                    send_combo(st["vk"], st.get("mods", ()), st.get("ext", False))
                    continue
                root = user32.GetAncestor(fg, 2) or fg  # GA_ROOT
                right = st.get("button") == "right"
                el = None
                if self.ok and self.findable(st):
                    deadline = time.time() + 2.0  # Menüs brauchen kurz zum Aufklappen
                    while True:
                        el = self._find(st, self._roots(root))
                        if el is not None or time.time() > deadline:
                            break
                        time.sleep(0.1)
                if el is not None:
                    if not right and int(st["ctype"]) in INVOKABLE:
                        try:
                            if self._invoke(el):
                                continue
                        except Exception:
                            pass
                    r = el.CurrentBoundingRectangle
                    click_at((r.left + r.right) // 2, (r.top + r.bottom) // 2, right)
                else:
                    click_at(*anchored_point(st, window_rect(root)), right)
            return True, f"{len(steps)} Schritt(e) ausgeführt"
        finally:
            user32.SetCursorPos(*start)


def anchored_point(st, rect):
    """Gemerkte Stelle relativ zur näheren Fensterkante – passt auch, wenn das Fenster anders groß ist."""
    l, t, r, b = rect
    w0, h0, rx, ry = st["w"], st["h"], st["rx"], st["ry"]
    x = l + rx if rx <= w0 / 2 else r - (w0 - rx)
    y = t + ry if ry <= h0 / 2 else b - (h0 - ry)
    return min(max(x, l + 1), r - 2), min(max(y, t + 1), b - 2)


def describe_step(st) -> str:
    if st["type"] == "key":
        mods = "".join({0x11: "Strg+", 0x10: "Shift+", 0x12: "Alt+"}.get(m, "") for m in st.get("mods", ()))
        return f"Taste {mods}{st.get('label') or hex(st['vk'])}"
    what = st.get("name") or st.get("aid")
    kind = CT_NAMES.get(st.get("ctype"), "")
    pre = "Rechtsklick" if st.get("button") == "right" else "Klick"
    return f"{pre} auf {kind} „{what}“" if what else f"{pre} auf Stelle {st['rx']},{st['ry']}"


# ---------------------------------------------------------------- Stifttaste

PEN_VK = {0x83: "single", 0x82: "double", 0x81: "long"}  # F20, F19, F18 (Microsoft-Standard für die hintere Taste)
PEN_LABEL = {"single": "1× drücken", "double": "2× drücken", "long": "lang drücken"}
PEN_CLI = {"einmal": "single", "doppelt": "double", "lang": "long"}
_MODIFIERS = {0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x14}


def _key_label(vk: int, scan: int, ext: bool) -> str:
    buf = ctypes.create_unicode_buffer(64)
    try:
        if user32.GetKeyNameTextW((scan << 16) | (1 << 24 if ext else 0), buf, 64):
            return buf.value
    except Exception:
        pass
    return hex(vk)


user32.GetKeyNameTextW.argtypes = [wt.LONG, wt.LPWSTR, ctypes.c_int]


class PenController:
    """Fängt Win+F20/F19/F18 ab (Microsoft-Standard der hinteren Stifttaste) – aber nur, solange Drawboard läuft
    und die Funktion eingeschaltet ist. Sonst ist kein Hook aktiv und Windows macht, was es immer macht."""

    def __init__(self, worker: Worker, uia: Uia, snips: SnipStore):
        self.worker, self.uia, self.snips = worker, uia, snips
        c = read_cfg()
        self.enabled = c.get("pen_enabled", True)
        self.do_single = c.get("pen_single", True)
        self.do_double = c.get("pen_double", True)
        self.do_long = c.get("pen_long", True)
        self.block_onenote = c.get("pen_block_onenote", False)
        self.macro = c.get("page_macro") or []
        self.ui_queue = None              # wird vom Einstellungsfenster gesetzt (für Ausschnitt-Overlay)
        self.last_seen = "noch keine"
        self.db_running = drawboard_is_running()
        self.hook_active = False
        self.recording = None             # Liste der Schritte während „Einlernen“
        self._rec_last = 0.0
        self._rec_until = 0.0
        self._down = set()
        self._win_vk = None
        self._swallowed_win = False
        self._kb = self._ms = None
        self._hook_failed = False
        self.actions = queue.Queue()
        self.fast = queue.Queue()         # nur für das Loslassen von Win – darf nie warten
        for target in (self._hook_thread, self._action_thread, self._fast_thread, self._watch_thread):
            threading.Thread(target=target, daemon=True).start()

    # --- Einstellungen
    _CFG = {"enabled": "pen_enabled", "do_single": "pen_single", "do_double": "pen_double",
            "do_long": "pen_long", "block_onenote": "pen_block_onenote"}

    def set(self, **kw):
        for k, v in kw.items():
            setattr(self, k, bool(v))
        write_cfg(**{self._CFG[k]: bool(v) for k, v in kw.items()})

    def want_hook(self):
        return self.recording is not None or (self.enabled and (self.db_running or self.block_onenote))

    # --- Threads
    def _watch_thread(self):
        while not self.worker.stop.is_set():
            try:
                self.db_running = drawboard_is_running()
                if self.recording is not None and time.time() > self._rec_until:
                    self.actions.put(("stop_recording",))
            except Exception:
                pass
            time.sleep(1.5)

    def _hook_thread(self):
        self._kb_proc = HOOKPROC(self._kb_cb)
        self._ms_proc = HOOKPROC(self._ms_cb)
        hmod = kernel32.GetModuleHandleW(None)
        msg = wt.MSG()
        while not self.worker.stop.is_set():
            want_kb, want_ms = self.want_hook(), self.recording is not None
            if want_kb and not self._kb:
                self._kb = user32.SetWindowsHookExW(13, self._kb_proc, hmod, 0)  # WH_KEYBOARD_LL
                if self._kb:
                    log.info("Stifttaste: Hook aktiv")
                    self._hook_failed = False
                elif not self._hook_failed:
                    self._hook_failed = True
                    log.warning("Tastatur-Hook fehlgeschlagen (%s)", ctypes.get_last_error())
            elif not want_kb and self._kb:
                user32.UnhookWindowsHookEx(self._kb)
                self._kb = None
                self._down.clear()
                log.info("Stifttaste: Hook aus")
            if want_ms and not self._ms:
                self._ms = user32.SetWindowsHookExW(14, self._ms_proc, hmod, 0)  # WH_MOUSE_LL
            elif not want_ms and self._ms:
                user32.UnhookWindowsHookEx(self._ms)
                self._ms = None
            self.hook_active = bool(self._kb)
            user32.MsgWaitForMultipleObjects(0, None, False, 300, 0x04FF)  # QS_ALLINPUT
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):  # PM_REMOVE
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        for h in (self._kb, self._ms):
            if h:
                user32.UnhookWindowsHookEx(h)

    def _fast_thread(self):
        while True:
            vk = self.fast.get()
            try:
                time.sleep(0.01)
                release_win_without_start_menu(vk)
            except Exception:
                log.exception("Win loslassen")

    def _action_thread(self):
        while True:
            a = self.actions.get()
            try:
                self._do(*a)
            except Exception as e:
                log.exception("Aktion %s", a[0])
                self.worker.event(f"Fehler ({a[0]}): {e}")

    # --- Hooks (müssen blitzschnell sein, sonst ruckelt die Tastatur)
    def _kb_cb(self, n, wp, lp):
        try:
            if n == 0 and self._on_key(wp, ctypes.cast(lp, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents):
                return 1
        except Exception:
            log.exception("Tastatur-Hook")
        return user32.CallNextHookEx(None, n, wp, lp)

    def _on_key(self, wp, k) -> bool:
        if k.dwExtraInfo == INJECT_MARK:
            return False
        down, vk = wp in (0x100, 0x104), k.vkCode
        if vk in (0x5B, 0x5C):  # Win
            if down:
                if self._win_vk is None:
                    self._win_vk, self._swallowed_win = vk, False
                return False
            if self._swallowed_win and vk == self._win_vk:
                self._win_vk, self._swallowed_win = None, False
                self.fast.put(vk)  # Win erst mit „Startmenü-Bremse“ loslassen
                return True
            self._win_vk = None
            return False
        if 0x7C <= vk <= 0x87:  # F13–F24
            kind = PEN_VK.get(vk)
            if not down:
                if vk in self._down:
                    self._down.discard(vk)
                    return True
                return False
            if vk in self._down:
                return True  # Tastenwiederholung beim Gedrückthalten
            win = self._win_vk is not None
            self.last_seen = (f"{'Win+' if win else ''}F{vk - 0x6F}"
                              + (f" ({PEN_LABEL[kind]})" if kind else "") + time.strftime(" um %H:%M:%S"))
            if kind and self._decide(kind):
                self._down.add(vk)
                if win:
                    self._swallowed_win = True
                return True
            return False
        if self.recording is not None and down and vk not in _MODIFIERS:
            mods = [m for m in (0x11, 0x10, 0x12) if user32.GetAsyncKeyState(m) & 0x8000]
            ext = bool(k.flags & 1)
            self.actions.put(("rec_key", vk, mods, ext, _key_label(vk, k.scanCode, ext), time.time()))
        return False

    def _ms_cb(self, n, wp, lp):
        try:
            if n == 0 and self.recording is not None and wp in (0x201, 0x204):  # L/R-Taste runter
                m = ctypes.cast(lp, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                if m.dwExtraInfo != INJECT_MARK:
                    self.actions.put(("rec_click", m.pt.x, m.pt.y, "left" if wp == 0x201 else "right", time.time()))
        except Exception:
            log.exception("Maus-Hook")
        return user32.CallNextHookEx(None, n, wp, lp)

    def _decide(self, kind) -> bool:
        """True = Taste schlucken (Windows/OneNote bekommt sie nicht)."""
        if self.recording is not None:
            self.actions.put(("stop_recording",))
            return True
        if self.enabled and self.db_running:
            if kind == "long" and self.do_long:
                self.actions.put(("snip", user32.GetForegroundWindow()))
                return True
            if kind == "single" and self.do_single:
                if drawboard_is_foreground():
                    self.actions.put(("page",))
                return True
            if kind == "double" and self.do_double:
                if drawboard_is_foreground():
                    self.actions.put(("paste",))
                return True
        return self.block_onenote

    def from_cli(self, kind):
        """Ersatzweg: Windows-Stifteinstellung startet „DrawboardKamera.exe --stift einmal|doppelt|lang“."""
        self.last_seen = f"Programmstart --stift ({PEN_LABEL[kind]})" + time.strftime(" um %H:%M:%S")
        if self.recording is not None:
            self.actions.put(("stop_recording",))
        elif self.enabled:
            if kind == "long" and self.do_long:
                self.actions.put(("snip", user32.GetForegroundWindow()))
            elif kind == "single" and self.do_single and drawboard_is_foreground():
                self.actions.put(("page",))
            elif kind == "double" and self.do_double and drawboard_is_foreground():
                self.actions.put(("paste",))

    # --- Aktionen
    def _do(self, what, *args):
        w = self.worker
        if what == "page":
            if not self.macro:
                w.event("Neue Seite: noch nicht eingelernt (Einstellungen → Stifttaste → Einlernen)")
                w.notify("„Neue Seite“ ist noch nicht eingelernt – Einstellungen öffnen → Stifttaste → Einlernen.")
                return
            ok, why = (self.uia.call(self.uia.replay, self.macro, timeout=30) or (False, "Zeitüberschreitung"))
            w.event(("Neue Seite eingefügt" if ok else "Neue Seite fehlgeschlagen") + f"  ({why})")
        elif what == "paste":
            snip = self.snips.latest()
            if not snip:
                w.event("Kein Ausschnitt vorhanden – erst lang drücken und Bereich aufziehen")
                return
            w.paste_private(snip[1], snip[0])
        elif what == "snip":
            if self.ui_queue:
                self.ui_queue.put(("snip", args[0]))
        elif what == "rec_click":
            self._rec_click(*args)
        elif what == "rec_key":
            vk, mods, ext, label, t = args
            if self.recording is not None and drawboard_is_foreground():
                self._rec_add({"type": "key", "vk": vk, "mods": mods, "ext": ext, "label": label}, t)
        elif what == "stop_recording":
            self.stop_recording()

    # --- Einlernen
    def start_recording(self):
        self.recording = []
        self._rec_last = time.time()
        self._rec_until = time.time() + 90
        self.worker.event("Einlernen gestartet – in Drawboard jetzt eine Seite einfügen, dann Stifttaste 1×")
        self.worker.notify("Einlernen: Jetzt in Drawboard wie gewohnt eine neue Seite einfügen. "
                           "Danach die Stifttaste einmal drücken.")

    def _rec_add(self, step, t):
        if self.recording is None:
            return
        step["gap"] = round(t - self._rec_last, 2)
        self._rec_last = t
        self.recording.append(step)
        self._rec_until = max(self._rec_until, time.time() + 30)
        self.worker.event(f"Eingelernt: Schritt {len(self.recording)} – {describe_step(step)}")

    def _rec_click(self, x, y, button, t):
        if self.recording is None:
            return
        under = user32.GetAncestor(user32.WindowFromPoint(wt.POINT(x, y)), 2)
        if not is_drawboard_window(under):
            return  # Klicks außerhalb von Drawboard (z. B. in dieses Fenster) zählen nicht
        fg = user32.GetForegroundWindow()
        root = user32.GetAncestor(fg, 2) if is_drawboard_window(fg) else under
        l, t_, r, b = window_rect(root)
        step = {"type": "click", "button": button, "rx": x - l, "ry": y - t_, "w": r - l, "h": b - t_}
        try:
            info = self.uia.call(self.uia.info_at, x, y, timeout=3) if self.uia.ok else None
        except Exception:
            info = None
        if info:
            step.update(name=info["name"], aid=info["aid"], ctype=info["ctype"], cls=info["cls"])
        self._rec_add(step, t)

    def stop_recording(self):
        steps, self.recording = self.recording, None
        if steps is None:
            return
        if steps:
            self.macro = steps
            write_cfg(page_macro=steps)
            self.worker.event(f"Einlernen fertig: {len(steps)} Schritt(e) gespeichert")
            self.worker.notify(f"Eingelernt ({len(steps)} Schritte). Ab jetzt: Stifttaste 1× = neue Seite.")
        else:
            self.worker.event("Einlernen beendet – keine Klicks in Drawboard erkannt, alter Ablauf bleibt")
        if self.ui_queue:
            self.ui_queue.put("show")


# ---------------------------------------------------------------- Autostart, Startmenü

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
FROZEN = getattr(sys, "frozen", False)


def autostart_command():
    if FROZEN:
        return f'"{sys.executable}" --autostart'
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return f'"{pyw}" "{os.path.abspath(__file__)}" --autostart'


def autostart_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP)
            return True
    except OSError:
        return False


def set_autostart(on: bool):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, APP, 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(k, APP)
            except OSError:
                pass


def ensure_shortcuts(first_run: bool):
    """Startmenü-Eintrag anlegen und Autostart-Pfad aktuell halten (falls die .exe verschoben wurde)."""
    try:
        if first_run or autostart_enabled():
            set_autostart(True)
        if not FROZEN:
            return
        exe = sys.executable
        lnk = os.path.join(os.environ["APPDATA"], r"Microsoft\Windows\Start Menu\Programs", "Drawboard-Kamera.lnk")
        if read_cfg().get("shortcut_target") == exe and os.path.exists(lnk):
            return
        q = lambda s: s.replace("'", "''")  # noqa: E731
        ps = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{q(lnk)}');"
              f"$s.TargetPath='{q(exe)}';$s.WorkingDirectory='{q(os.path.dirname(exe))}';"
              f"$s.Description='Drawboard-Kamera Einstellungen';$s.Save()")
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                       creationflags=0x08000000, timeout=60)  # CREATE_NO_WINDOW
        write_cfg(shortcut_target=exe)
    except Exception as e:
        log.warning("Verknüpfungen: %s", e)


def make_icon(size=64):
    im = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((2, 2, 62, 62), 12, fill=(21, 101, 192, 255))
    d.rounded_rectangle((10, 22, 54, 50), 5, fill="white")
    d.polygon([(22, 22), (26, 15), (38, 15), (42, 22)], fill="white")
    d.ellipse((23, 26, 41, 44), fill=(21, 101, 192, 255))
    d.ellipse((27, 30, 37, 40), fill="white")
    if size != 64:
        big = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        f = size / 64
        d = ImageDraw.Draw(big)
        d.rounded_rectangle((2 * f, 2 * f, 62 * f, 62 * f), 12 * f, fill=(21, 101, 192, 255))
        d.rounded_rectangle((10 * f, 22 * f, 54 * f, 50 * f), 5 * f, fill="white")
        d.polygon([(22 * f, 22 * f), (26 * f, 15 * f), (38 * f, 15 * f), (42 * f, 22 * f)], fill="white")
        d.ellipse((23 * f, 26 * f, 41 * f, 44 * f), fill=(21, 101, 192, 255))
        d.ellipse((27 * f, 30 * f, 37 * f, 40 * f), fill="white")
        return big
    return im


# ---------------------------------------------------------------- Ausschnitt aufziehen

class SnipOverlay:
    """Standbild des Bildschirms unter dem Stift, Bereich mit dem Stift aufziehen. Esc oder nur Tippen = abbrechen.
    Berührt die Windows-Zwischenablage nicht (darum nicht das Windows-Snipping-Tool, das schreibt immer hinein)."""

    def __init__(self, root, prev_hwnd, on_done):
        self.prev_hwnd, self.on_done = prev_hwnd, on_done
        x, y = cursor_pos()
        self.mon = l, t, r, b = monitor_rect_at(x, y)
        w, h = r - l, b - t
        self.shot = ImageGrab.grab(bbox=(l, t, r, b), all_screens=True).convert("RGB")
        self.sx, self.sy = self.shot.width / w, self.shot.height / h  # falls Windows doch skaliert
        self.full = self.shot if self.shot.size == (w, h) else self.shot.resize((w, h))  # Anzeige 1:1 in Fensterpixeln
        self.bg = ImageTk.PhotoImage(ImageEnhance.Brightness(self.full).enhance(0.6))
        self.start = None
        self.last_box = None
        self.bright = None
        self.closed = False
        self._pending = False

        self.top = tk.Toplevel(root)
        self.top.overrideredirect(True)
        self.top.geometry(f"{w}x{h}+{l}+{t}")
        self.top.attributes("-topmost", True)
        self.c = tk.Canvas(self.top, width=w, height=h, highlightthickness=0, cursor="crosshair", bd=0)
        self.c.pack()
        self.c.create_image(0, 0, anchor="nw", image=self.bg)
        self.c_img = self.c.create_image(0, 0, anchor="nw")
        self.rect = self.c.create_rectangle(0, 0, 0, 0, outline="#2196F3", width=3, state="hidden")
        hint = "Bereich mit dem Stift aufziehen  ·  Esc oder kurz tippen = abbrechen"
        tx = self.c.create_text(w // 2, 36, text=hint, fill="white", font=("Segoe UI", 14, "bold"))
        bx = self.c.bbox(tx)
        self.c.tag_lower(self.c.create_rectangle(bx[0] - 14, bx[1] - 8, bx[2] + 14, bx[3] + 8,
                                                 fill="#1565C0", outline=""), tx)
        self.c.bind("<ButtonPress-1>", self._press)
        self.c.bind("<B1-Motion>", self._move)
        self.c.bind("<ButtonRelease-1>", self._release)
        self.top.bind("<Escape>", lambda e: self.close(None))
        self.c.bind("<ButtonPress-3>", lambda e: self.close(None))
        self.top.after(30000, lambda: self.close(None))
        self.top.after(10, self._focus)

    def _focus(self):
        try:
            self.top.lift()
            self.top.focus_force()
        except Exception:
            pass

    def _box(self, e):
        x0, y0 = self.start
        return min(x0, e.x), min(y0, e.y), max(x0, e.x), max(y0, e.y)

    def _press(self, e):
        self.start = (e.x, e.y)
        self.c.coords(self.rect, e.x, e.y, e.x, e.y)
        self.c.itemconfigure(self.rect, state="normal")

    def _move(self, e):
        if not self.start:
            return
        self.last_box = self._box(e)
        self.c.coords(self.rect, *self.last_box)
        if not self._pending:  # helle Vorschau des Bereichs, gedrosselt
            self._pending = True
            self.top.after(35, self._update_bright)

    def _update_bright(self):
        self._pending = False
        if self.closed or not self.start:
            return
        x0, y0, x1, y1 = self.last_box
        if x1 - x0 > 2 and y1 - y0 > 2:
            self.bright = ImageTk.PhotoImage(self.full.crop((x0, y0, x1, y1)))
            self.c.itemconfigure(self.c_img, image=self.bright)
            self.c.coords(self.c_img, x0, y0)
            self.c.tag_raise(self.rect)

    def _release(self, e):
        if not self.start:
            return
        x0, y0, x1, y1 = self._box(e)
        if x1 - x0 < 8 or y1 - y0 < 8:
            self.close(None)
            return
        crop = self.shot.crop((round(x0 * self.sx), round(y0 * self.sy), round(x1 * self.sx), round(y1 * self.sy)))
        self.c.itemconfigure(self.rect, outline="#43A047", width=5)  # kurz grün = gespeichert
        self.top.after(150, lambda: self.close(crop))

    def close(self, img):
        if self.closed:
            return
        self.closed = True
        try:
            self.top.destroy()
        except Exception:
            pass
        if self.prev_hwnd and user32.IsWindow(self.prev_hwnd):
            user32.SetForegroundWindow(self.prev_hwnd)
        self.on_done(img)


# ---------------------------------------------------------------- Einstellungsfenster

class SettingsWindow:
    """Öffnet sich nur auf Wunsch: Klick aufs Taskleisten-Symbol, Startmenü oder .exe nochmal starten."""

    def __init__(self, worker: Worker, cloud: Cloud, pen: PenController, snips: SnipStore):
        self.worker, self.cloud, self.pen, self.snips = worker, cloud, pen, snips
        self.icon = None
        self.queue = queue.Queue()
        pen.ui_queue = self.queue
        self.visible = False
        self.last_foreign_fg = "–"
        self.overlay = None
        self._thumb_version = -1
        self._ticks = 0

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(TITLE)
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self.hide)
        self.scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        try:
            for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
                tkfont.nametofont(name).configure(family="Segoe UI", size=10)
        except Exception:
            pass
        try:
            self._icon_img = ImageTk.PhotoImage(make_icon(256))
            self.root.iconphoto(True, self._icon_img)
        except Exception:
            pass
        self._build()
        self.root.after(300, self._tick)

    def _build(self):
        r = self.root
        f = ttk.Frame(r, padding=14)
        f.grid(sticky="nsew")

        self.v_status = tk.StringVar()
        ttk.Label(f, textvariable=self.v_status, font=("Segoe UI", 11, "bold"), wraplength=int(460 * self.scale)).grid(
            row=0, column=0, sticky="w", pady=(0, 10))

        nb = ttk.Notebook(f)
        nb.grid(row=1, column=0, sticky="nsew")
        photos = ttk.Frame(nb, padding=4)
        pen_tab = ttk.Frame(nb, padding=4)
        nb.add(photos, text="  Fotos vom Handy  ")
        nb.add(pen_tab, text="  Stifttaste  ")
        self._build_photos(photos)
        self._build_pen(pen_tab)

        ttk.Label(f, text="Letzte Ereignisse:").grid(row=2, column=0, sticky="w", pady=(8, 0))
        self.events = tk.Listbox(f, height=6, width=82, activestyle="none")
        self.events.grid(row=3, column=0, sticky="ew")

        bar = ttk.Frame(f)
        bar.grid(row=4, column=0, sticky="ew", pady=(10, 0))
        ttk.Button(bar, text="Log-Ordner öffnen", command=lambda: os.startfile(CFG_DIR)).pack(side="left")
        ttk.Button(bar, text="Programm beenden", command=self.quit).pack(side="left", padx=8)
        ttk.Button(bar, text="Schließen (läuft weiter)", command=self.hide).pack(side="right")

    def _build_pen(self, f):
        pad = {"padx": 12, "pady": 4}
        p = self.pen
        wl = int(470 * self.scale)
        self.v_pen = tk.BooleanVar(value=p.enabled)
        ttk.Checkbutton(f, text="Hintere Stifttaste umbelegen, solange Drawboard läuft", variable=self.v_pen,
                        command=lambda: p.set(enabled=self.v_pen.get())).grid(row=0, column=0, sticky="w", **pad)

        box = ttk.LabelFrame(f, text="Belegung (nur wenn Drawboard offen ist)", padding=8)
        box.grid(row=1, column=0, sticky="ew", **pad)
        self.v_single = tk.BooleanVar(value=p.do_single)
        self.v_long = tk.BooleanVar(value=p.do_long)
        self.v_double = tk.BooleanVar(value=p.do_double)
        ttk.Checkbutton(box, text="1× drücken – neue Seite einfügen (wie in Drawboard eingestellt)",
                        variable=self.v_single, command=lambda: p.set(do_single=self.v_single.get())).grid(
            row=0, column=0, columnspan=3, sticky="w")
        self.v_macro = tk.StringVar()
        ttk.Label(box, textvariable=self.v_macro, foreground="#555", wraplength=wl).grid(
            row=1, column=0, columnspan=3, sticky="w", padx=(24, 0))
        bb = ttk.Frame(box)
        bb.grid(row=2, column=0, columnspan=3, sticky="w", padx=(24, 0), pady=(4, 8))
        ttk.Button(bb, text="Einlernen …", command=self._start_recording).pack(side="left")
        ttk.Button(bb, text="Testen (3 Sek. Zeit für Drawboard)", command=self._test_page).pack(side="left", padx=8)
        ttk.Checkbutton(box, text="Lang drücken – Bildschirmausschnitt mit dem Stift aufziehen (geht in eigene Ablage)",
                        variable=self.v_long, command=lambda: p.set(do_long=self.v_long.get())).grid(
            row=3, column=0, columnspan=3, sticky="w")
        ttk.Checkbutton(box, text="2× drücken – letzten Ausschnitt in Drawboard einfügen",
                        variable=self.v_double, command=lambda: p.set(do_double=self.v_double.get())).grid(
            row=4, column=0, columnspan=3, sticky="w")
        ttk.Label(box, text="Ausschnitte landen nicht in der normalen Zwischenablage – Strg+C/Strg+V bleiben, wie sie sind.",
                  foreground="#555", wraplength=wl).grid(row=5, column=0, columnspan=3, sticky="w", pady=(4, 0))

        self.v_block = tk.BooleanVar(value=p.block_onenote)
        ttk.Checkbutton(f, text="OneNote-Start durch die Stifttaste auch ohne Drawboard unterdrücken",
                        variable=self.v_block, command=lambda: p.set(block_onenote=self.v_block.get())).grid(
            row=2, column=0, sticky="w", **pad)

        sbox = ttk.LabelFrame(f, text="Letzter Ausschnitt", padding=8)
        sbox.grid(row=3, column=0, sticky="ew", **pad)
        self.l_thumb = ttk.Label(sbox, text="noch keiner")
        self.l_thumb.grid(row=0, column=0, rowspan=2, sticky="w")
        ttk.Button(sbox, text="Ausschnitt aufnehmen", command=lambda: self.queue.put(("snip", None))).grid(
            row=0, column=1, sticky="w", padx=10)
        ttk.Button(sbox, text="Ordner öffnen", command=lambda: os.startfile(SNIP_DIR)).grid(
            row=1, column=1, sticky="w", padx=10)

        self.v_pen_diag = tk.StringVar()
        ttk.Label(f, textvariable=self.v_pen_diag, foreground="#555", wraplength=wl).grid(
            row=4, column=0, sticky="w", **pad)

    def _start_recording(self):
        self.pen.start_recording()
        self.hide()

    def _test_page(self):
        def run():
            for i in (3, 2, 1):
                self.worker.set_status(f"Test „Neue Seite“: Jetzt zu Drawboard wechseln … {i}")
                time.sleep(1)
            self.pen.actions.put(("page",))
        threading.Thread(target=run, daemon=True).start()

    def _snip_done(self, img):
        self.overlay = None
        if img is None:
            self.worker.event("Ausschnitt abgebrochen")
            return
        name = self.snips.add(img)
        self.worker.event(f"Ausschnitt gespeichert: {name} ({img.width}×{img.height}) – Stifttaste 2× zum Einfügen")

    def start_snip(self, prev_hwnd):
        if self.overlay is not None:
            return
        if prev_hwnd is None:  # über den Knopf im Fenster: Fenster erst weg
            self.hide()
            self.root.update()
            time.sleep(0.25)
            prev_hwnd = user32.GetForegroundWindow()
        try:
            self.overlay = SnipOverlay(self.root, prev_hwnd, self._snip_done)
        except Exception as e:
            log.exception("Ausschnitt")
            self.overlay = None
            self.worker.event(f"Ausschnitt fehlgeschlagen: {e}")

    def _build_photos(self, f):
        pad = {"padx": 12, "pady": 6}
        box = ttk.LabelFrame(f, text="Was soll mit neuen Fotos passieren?", padding=8)
        box.grid(row=1, column=0, columnspan=2, sticky="ew", **pad)
        self.v_mode = tk.StringVar(value=self.worker.mode)
        for i, (key, label) in enumerate(MODES.items()):
            ttk.Radiobutton(box, text=label, value=key, variable=self.v_mode,
                            command=lambda: self.worker.set_mode(self.v_mode.get())).grid(row=i, column=0, sticky="w")

        self.v_auto = tk.BooleanVar(value=autostart_enabled())
        ttk.Checkbutton(f, text="Mit Windows starten (unsichtbar im Hintergrund)", variable=self.v_auto,
                        command=lambda: set_autostart(self.v_auto.get())).grid(row=2, column=0, columnspan=2,
                                                                               sticky="w", **pad)

        cbox = ttk.LabelFrame(f, text="TUHH-Cloud", padding=8)
        cbox.grid(row=3, column=0, columnspan=2, sticky="ew", **pad)
        self.v_cloud = tk.StringVar()
        ttk.Label(cbox, textvariable=self.v_cloud).grid(row=0, column=0, columnspan=2, sticky="w")
        self.b_connect = ttk.Button(cbox, text="Verbinden", command=self.worker.start_login)
        self.b_connect.grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.b_logout = ttk.Button(cbox, text="Abmelden", command=self._logout)
        self.b_logout.grid(row=1, column=1, sticky="w", padx=8, pady=(6, 0))

        dbox = ttk.LabelFrame(f, text="Test & Diagnose", padding=8)
        dbox.grid(row=4, column=0, columnspan=2, sticky="ew", **pad)
        ttk.Button(dbox, text="Einfügen testen (3 Sek. Zeit, um zu Drawboard zu wechseln)",
                   command=self.worker.test_paste).grid(row=0, column=0, sticky="w")
        self.v_fg = tk.StringVar()
        ttk.Label(dbox, textvariable=self.v_fg, wraplength=int(460 * self.scale), foreground="#555").grid(
            row=1, column=0, sticky="w", pady=(6, 0))

    def _logout(self):
        self.cloud.logout()
        self.worker.event("Von der Cloud abgemeldet")

    def show(self):
        self.visible = True
        self.v_mode.set(self.worker.mode)
        self.v_auto.set(autostart_enabled())
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(200, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()
        self._refresh()

    def hide(self):
        self.visible = False
        self.root.withdraw()

    def quit(self):
        self.worker.stop.set()
        try:
            if self.icon:
                self.icon.stop()
        finally:
            self.root.destroy()

    def _refresh(self):
        self.v_status.set(self.worker.status)
        if self.v_mode.get() != self.worker.mode:  # z. B. über das Taskleisten-Menü geändert
            self.v_mode.set(self.worker.mode)
        c = self.cloud
        self.v_cloud.set(f"✓ Verbunden als {c.login_name}  (Ordner „{FOLDER}“)" if c.ok else "Nicht verbunden")
        self.b_connect.configure(text="Neu verbinden" if c.ok else "Verbinden")
        self.b_logout.state(["!disabled"] if c.ok else ["disabled"])
        self.v_fg.set("Zuletzt aktives Fenster: " + self.last_foreign_fg)
        items = list(self.events.get(0, "end"))
        if items != self.worker.events:
            self.events.delete(0, "end")
            for e in self.worker.events:
                self.events.insert("end", e)
        self._refresh_pen()

    def _refresh_pen(self):
        p = self.pen
        for var, val in ((self.v_pen, p.enabled), (self.v_single, p.do_single), (self.v_double, p.do_double),
                         (self.v_long, p.do_long), (self.v_block, p.block_onenote)):
            if var.get() != val:
                var.set(val)
        if p.recording is not None:
            self.v_macro.set(f"Einlernen läuft … bisher {len(p.recording)} Schritt(e). Fertig → Stifttaste 1× drücken.")
        elif p.macro:
            names = " → ".join(describe_step(s) for s in p.macro[:4]) + (" → …" if len(p.macro) > 4 else "")
            self.v_macro.set(f"Eingelernt ({len(p.macro)} Schritte): {names}")
        else:
            self.v_macro.set("Noch nicht eingelernt: „Einlernen …“ drücken, dann in Drawboard einmal wie gewohnt "
                             "eine neue Seite einfügen und zum Schluss die Stifttaste 1× drücken.")
        uia = "ja" if self.pen.uia.ok else ("lädt …" if not self.pen.uia.ready.is_set() else "nein – Klick an Stelle")
        self.v_pen_diag.set(f"Zuletzt erkannte Stifttaste: {p.last_seen}\n"
                            f"Drawboard läuft: {'ja' if p.db_running else 'nein'}  ·  "
                            f"Stifttaste abgefangen: {'ja' if p.hook_active else 'nein'}  ·  Knöpfe finden: {uia}")
        if self.snips.version != self._thumb_version:
            self._thumb_version = self.snips.version
            snip = self.snips.latest()
            if snip:
                try:
                    im = Image.open(io.BytesIO(snip[1]))
                    im.thumbnail((int(220 * self.scale), int(110 * self.scale)))
                    self._thumb = ImageTk.PhotoImage(im)
                    self.l_thumb.configure(image=self._thumb, text="")
                except Exception:
                    pass

    def _tick(self):
        try:
            while True:
                cmd = self.queue.get_nowait()
                if cmd == "show":
                    self.show()
                elif cmd == "quit":
                    self.quit()
                    return
                elif isinstance(cmd, tuple) and cmd[0] == "snip":
                    self.start_snip(cmd[1])
        except queue.Empty:
            pass
        self._ticks += 1
        if self._ticks % 8 == 0:  # alle ~0,4 s
            try:
                hwnd = user32.GetForegroundWindow()
                if hwnd and window_pid_exe(hwnd)[0] != MY_PID:
                    self.last_foreign_fg = foreground_info()
                if self.visible:
                    self._refresh()
            except Exception:
                pass
        self.root.after(50, self._tick)


# ---------------------------------------------------------------- Start

def enable_sharp_rendering():
    """Windows sagen: Wir zeichnen selbst in voller Auflösung → kein unscharfes Hochskalieren."""
    try:
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # PER_MONITOR_AWARE_V2
            return
    except Exception:
        pass
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


def selftest():
    """Für den Build-Server: prüft die Windows-Teile, die sich nicht ohne Windows testen lassen."""
    lines, ok = [], True

    def check(name, fn):
        nonlocal ok
        try:
            lines.append(f"OK    {name}: {fn()}")
        except Exception as e:
            ok = False
            lines.append(f"FEHLER {name}: {type(e).__name__}: {e}")

    def hook():
        proc = HOOKPROC(lambda n, w, l: user32.CallNextHookEx(None, n, w, l))
        h = user32.SetWindowsHookExW(13, proc, kernel32.GetModuleHandleW(None), 0)
        if not h:
            raise OSError(ctypes.get_last_error())
        user32.UnhookWindowsHookEx(h)
        return "Tastatur-Hook an/aus"

    def clip():
        before = clipboard_snapshot()
        text = "Selbsttest Ä".encode("utf-16-le") + b"\0\0"
        clipboard_restore([(13, text)])  # CF_UNICODETEXT
        got = dict(clipboard_snapshot() or [])
        if not got.get(13, b"").startswith(text[:-2]):
            raise RuntimeError(f"gelesen: {got.get(13)!r}")
        img = Image.new("RGB", (40, 20), "red")
        buf = io.BytesIO()
        img.save(buf, "PNG")
        dib, png = image_to_clipboard_formats(buf.getvalue())
        set_clipboard(dib, png)
        if before is not None:
            clipboard_restore(before)
        return f"Text+Bild geschrieben/gelesen, vorher {len(before or [])} Formate"

    def uia():
        u = Uia()
        u.ready.wait(60)
        if not u.ok:
            raise RuntimeError(u.error or "nicht bereit")
        name = u.call(lambda: u.uia.GetRootElement().CurrentName)
        info = u.call(u.info_at, 5, 5)
        roots = u.call(lambda: len(u._roots(user32.GetDesktopWindow())))
        return f"Desktop „{name}“, Element bei (5,5): {info and info['ctype']}, Wurzeln: {roots}"

    def screen():
        x, y = cursor_pos()
        l, t, r, b = monitor_rect_at(x, y)
        im = ImageGrab.grab(bbox=(l, t, min(r, l + 200), min(b, t + 100)), all_screens=True)
        return f"Monitor {(l, t, r, b)}, Screenshot {im.size}"

    def snips():
        s = SnipStore()
        s.add(Image.new("RGB", (10, 10), "blue"))
        return f"letzter: {s.latest()[0]}"

    check("Hook", hook)
    check("Zwischenablage", clip)
    check("UI Automation", uia)
    check("Bildschirm", screen)
    check("Ausschnitt-Ablage", snips)
    def detect():
        running = drawboard_is_running()
        if running and os.environ.get("CI"):  # auf dem Build-Server gibt es kein Drawboard
            raise RuntimeError(f"hält fälschlich etwas für Drawboard: {drawboard_pids()}")
        return f"läuft: {running}, vorne: {drawboard_is_foreground()}"

    check("Drawboard-Erkennung", detect)
    out = "\n".join(lines)
    with open(os.path.join(CFG_DIR, "selftest.txt"), "w", encoding="utf-8") as f:
        f.write(out + "\n")
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        print(out, flush=True)
    except Exception:
        pass
    os._exit(0 if ok else 1)


user32.GetDesktopWindow.restype = wt.HWND


def main():
    if "--selftest" in sys.argv:
        enable_sharp_rendering()
        selftest()
    autostart = "--autostart" in sys.argv
    pen_kind = None
    if "--stift" in sys.argv:
        i = sys.argv.index("--stift")
        pen_kind = PEN_CLI.get(sys.argv[i + 1].lower()) if i + 1 < len(sys.argv) else None
    kernel32.CreateMutexW(None, False, "Local\\DrawboardCamSingleInstance")
    already = ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS
    show_event = kernel32.CreateEventW(None, False, False, "Local\\DrawboardCamShowSettings")
    pen_events = {k: kernel32.CreateEventW(None, False, False, f"Local\\DrawboardCamPen_{k}") for k in PEN_LABEL}
    if already:
        if pen_kind and pen_events.get(pen_kind):
            kernel32.SetEvent(pen_events[pen_kind])  # laufendes Programm soll die Stift-Aktion ausführen
        elif not autostart and show_event:
            kernel32.SetEvent(show_event)  # laufendes Programm soll sein Fenster zeigen
        return
    if pen_kind:
        autostart = True  # nicht das Fenster aufreißen
    kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), 0x4000)  # BELOW_NORMAL

    enable_sharp_rendering()
    first_run = not os.path.exists(CFG_FILE)
    threading.Thread(target=ensure_shortcuts, args=(first_run,), daemon=True).start()

    cloud = Cloud()
    worker = Worker(cloud)
    snips = SnipStore()
    pen = PenController(worker, Uia(), snips)
    win = SettingsWindow(worker, cloud, pen, snips)

    def tray_mode(mode):
        return pystray.MenuItem(MODES[mode], lambda i, it: worker.set_mode(mode),
                                checked=lambda it: worker.mode == mode, radio=True)

    menu = pystray.Menu(
        pystray.MenuItem("Einstellungen öffnen", lambda i, it: win.queue.put("show"), default=True),
        pystray.Menu.SEPARATOR,
        tray_mode("auto"), tray_mode("clipboard"), tray_mode("off"),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Stifttaste in Drawboard umbelegen", lambda i, it: pen.set(enabled=not pen.enabled),
                         checked=lambda it: pen.enabled),
        pystray.MenuItem("Ausschnitt aufnehmen", lambda i, it: win.queue.put(("snip", None))),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Beenden", lambda i, it: win.queue.put("quit")),
    )
    icon = pystray.Icon(APP, make_icon(), TITLE, menu)
    worker.icon = icon
    win.icon = icon

    def wait_for_show():
        while not worker.stop.is_set():
            if show_event and kernel32.WaitForSingleObject(show_event, 1000) == 0:
                win.queue.put("show")

    kinds = [k for k, h in pen_events.items() if h]
    handles = (wt.HANDLE * len(kinds))(*[pen_events[k] for k in kinds])

    def wait_for_pen_cli():
        while kinds and not worker.stop.is_set():
            r = kernel32.WaitForMultipleObjects(len(kinds), handles, False, 1000)
            if r < len(kinds):
                pen.from_cli(kinds[r])

    threading.Thread(target=worker.loop, daemon=True).start()
    threading.Thread(target=wait_for_show, daemon=True).start()
    threading.Thread(target=wait_for_pen_cli, daemon=True).start()
    icon.run_detached()

    if not cloud.ok and not autostart:
        worker.start_login()
    if not autostart:  # von Hand gestartet → Fenster zeigen; beim Windows-Start nicht
        win.queue.put("show")

    log.info("Gestartet%s", " (Autostart)" if autostart else "")
    win.root.mainloop()
    worker.stop.set()
    try:
        icon.stop()
    except Exception:
        pass
    log.info("Beendet")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log.exception("Absturz")
        raise
