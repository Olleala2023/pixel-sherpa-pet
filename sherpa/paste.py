# -*- coding: utf-8 -*-
"""Вставка текста под курсор в любой программе: буфер обмена + Ctrl+V, потом старый буфер возвращается.

Порядок как в Hex (src/windows/paste.rs, MIT):
1. снимок буфера (все форматы, что лежат в памяти: текст, HTML, картинка DIB, список файлов);
2. ждём, пока пользователь отпустит Shift/Alt/Win (иначе уйдёт Ctrl+Alt+V);
3. впереди рабочий стол или панель задач — возвращаем окно, где начали говорить; не вышло — текст
   остаётся в буфере, Ctrl+V не шлём (вставлять некуда);
4. текст в буфер с пометками «не в журнал Win+V и не в облако»;
5. Ctrl+V через SendInput со скан-кодами (без них терминал VS Code не вставляет); удалённый рабочий
   стол (mstsc, msrdc) получает текст позже, ему — пауза;
6. через RESTORE_S старый буфер возвращается, если за это время никто не скопировал своё.
Звать из фонового потока: тут паузы.
"""
from __future__ import annotations

import ctypes
import logging
import os
import time
from ctypes import wintypes

from .keyhook import MARK, key_input, send_keys

log = logging.getLogger("sherpa.paste")

CF_UNICODETEXT = 13
GDI_FORMATS = {2, 3, 9, 14, 0x80, 0x81, 0x82, 0x83, 0x8E}  # не память, а объекты GDI — снимок не берём
GMEM_MOVEABLE = 0x2
VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN, VK_V = 0x10, 0x11, 0x12, 0x5B, 0x5C, 0x56
SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
                 "TopLevelWindowForOverflowXamlIsland"}
REMOTE = {"mstsc", "msrdc"}
RESTORE_S = 0.5
REMOTE_PASTE_DELAY_S, REMOTE_RESTORE_S = 0.4, 3.0
MAX_SNAPSHOT = 64 * 1024 * 1024


def _api():
    u = ctypes.WinDLL("user32", use_last_error=True)
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    H = ctypes.c_void_p
    for name, args, res in (
        ("OpenClipboard", [wintypes.HWND], wintypes.BOOL), ("CloseClipboard", [], wintypes.BOOL),
        ("EmptyClipboard", [], wintypes.BOOL), ("EnumClipboardFormats", [wintypes.UINT], wintypes.UINT),
        ("GetClipboardData", [wintypes.UINT], H), ("SetClipboardData", [wintypes.UINT, H], H),
        ("GetClipboardSequenceNumber", [], wintypes.DWORD),
        ("RegisterClipboardFormatW", [wintypes.LPCWSTR], wintypes.UINT),
        ("GetForegroundWindow", [], wintypes.HWND), ("SetForegroundWindow", [wintypes.HWND], wintypes.BOOL),
        ("GetClassNameW", [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
        ("GetWindowThreadProcessId", [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
        ("IsWindow", [wintypes.HWND], wintypes.BOOL), ("IsWindowVisible", [wintypes.HWND], wintypes.BOOL),
        ("IsIconic", [wintypes.HWND], wintypes.BOOL), ("GetAsyncKeyState", [ctypes.c_int], ctypes.c_short),
        ("GetWindowTextW", [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
        ("GetKeyboardLayout", [wintypes.DWORD], H),
        ("MapVirtualKeyExW", [wintypes.UINT, wintypes.UINT, H], wintypes.UINT),
    ):
        f = getattr(u, name)
        f.argtypes, f.restype = args, res
    for name, args, res in (
        ("GlobalAlloc", [wintypes.UINT, ctypes.c_size_t], H), ("GlobalLock", [H], H),
        ("GlobalUnlock", [H], wintypes.BOOL), ("GlobalSize", [H], ctypes.c_size_t), ("GlobalFree", [H], H),
        ("OpenProcess", [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
        ("CloseHandle", [wintypes.HANDLE], wintypes.BOOL),
        ("QueryFullProcessImageNameW", [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                        ctypes.POINTER(wintypes.DWORD)], wintypes.BOOL),
    ):
        f = getattr(k, name)
        f.argtypes, f.restype = args, res
    return u, k


_U = _K = None


def api():
    global _U, _K
    if _U is None:
        _U, _K = _api()
    return _U, _K


class Clipboard:
    """Открытый буфер обмена: with Clipboard() as cb. Занят другой программой — несколько попыток."""

    def __enter__(self):
        u, _ = api()
        for _ in range(25):
            if u.OpenClipboard(None):
                return self
            time.sleep(0.02)
        raise OSError("буфер обмена занят другой программой")

    def __exit__(self, *exc):
        api()[0].CloseClipboard()


def _put(fmt: int, data: bytes) -> bool:
    u, k = api()
    h = k.GlobalAlloc(GMEM_MOVEABLE, max(1, len(data)))
    if not h:
        return False
    p = k.GlobalLock(h)
    if p:
        ctypes.memmove(p, data, len(data))
        k.GlobalUnlock(h)
    if not u.SetClipboardData(fmt, h):
        k.GlobalFree(h)
        return False
    return True


def _private_marks() -> None:
    """Не класть в журнал буфера (Win+V) и в облачный буфер. Пустые форматы, их видит только Windows."""
    u, _ = api()
    _put(u.RegisterClipboardFormatW("ExcludeClipboardContentFromMonitorProcessing"), b"\0")
    _put(u.RegisterClipboardFormatW("CanIncludeInClipboardHistory"), (0).to_bytes(4, "little"))
    _put(u.RegisterClipboardFormatW("CanUploadToCloudClipboard"), (0).to_bytes(4, "little"))


def snapshot() -> list[tuple[int, bytes]] | None:
    """Всё, что лежит в буфере в памяти. None — снять не вышло (слишком много, частный формат), не вернём."""
    u, k = api()
    out, total = [], 0
    with Clipboard():
        fmt = u.EnumClipboardFormats(0)
        while fmt:
            if fmt not in GDI_FORMATS:
                h = u.GetClipboardData(fmt)
                size = k.GlobalSize(h) if h else 0
                if size:
                    total += size
                    if total > MAX_SNAPSHOT:
                        return None
                    p = k.GlobalLock(h)
                    if p:
                        out.append((fmt, ctypes.string_at(p, size)))
                        k.GlobalUnlock(h)
            fmt = u.EnumClipboardFormats(fmt)
    return out


def set_text(text: str, private: bool = True) -> int:
    """Текст в буфер. Возвращает номер буфера после записи (GetClipboardSequenceNumber)."""
    u, _ = api()
    with Clipboard():
        u.EmptyClipboard()
        if not _put(CF_UNICODETEXT, (text + "\0").encode("utf-16-le")):
            raise OSError("не получилось положить текст в буфер обмена")
        if private:
            _private_marks()
    return u.GetClipboardSequenceNumber()


def get_text() -> str | None:
    u, k = api()
    with Clipboard():
        h = u.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return None
        p = k.GlobalLock(h)
        try:
            return ctypes.wstring_at(p) if p else None
        finally:
            k.GlobalUnlock(h)


def restore(snap: list[tuple[int, bytes]]) -> None:
    u, _ = api()
    with Clipboard():
        u.EmptyClipboard()
        for fmt, data in snap:
            _put(fmt, data)
        if snap:
            _private_marks()  # в журнале Win+V это уже есть — второй раз не нужно


# --- окно впереди ---
def window_class(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    api()[0].GetClassNameW(hwnd, buf, 256)
    return buf.value


def window_pid(hwnd) -> int:
    pid = wintypes.DWORD()
    api()[0].GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def process_name(pid: int) -> str:
    _, k = api()
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = wintypes.DWORD(1024)
        if not k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return ""
        return os.path.splitext(os.path.basename(buf.value))[0].lower()
    finally:
        k.CloseHandle(h)


def process_elevated(pid: int) -> str:
    """«да» / «нет» / «отказано» — окно с правами администратора не принимает ввод от обычной программы (UIPI).
    Токен чужого повышенного процесса из обычного не прочитать: отказ в доступе сам и есть намёк на админа."""
    if not pid:
        return "?"
    _, k = api()
    h = k.OpenProcess(0x1000, False, pid)
    if not h:
        return "отказано"
    try:
        a = ctypes.WinDLL("advapi32", use_last_error=True)
        a.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        a.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                          ctypes.POINTER(wintypes.DWORD)]
        tok = wintypes.HANDLE()
        if not a.OpenProcessToken(h, 0x8, ctypes.byref(tok)):  # TOKEN_QUERY
            return "отказано"
        try:
            elev, n = wintypes.DWORD(), wintypes.DWORD()
            if not a.GetTokenInformation(tok, 20, ctypes.byref(elev), 4, ctypes.byref(n)):  # TokenElevation
                return "?"
            return "да" if elev.value else "нет"
        finally:
            k.CloseHandle(tok)
    except (OSError, AttributeError):
        return "?"
    finally:
        k.CloseHandle(h)


def describe(hwnd) -> str:
    """Окно для журнала: программа, класс, права. Заголовок не пишем — в нём бывает личное."""
    try:
        if not hwnd:
            return "окна нет"
        pid = window_pid(hwnd)
        return f"{process_name(pid) or '?'} (класс {window_class(hwnd)}, pid {pid}, админ: {process_elevated(pid)})"
    except Exception as e:  # noqa: BLE001 — журнал не должен ронять вставку
        return f"не описать: {e}"


def foreground():
    return api()[0].GetForegroundWindow()


def is_shell(hwnd) -> bool:
    """Рабочий стол, панель задач — вставлять некуда."""
    if not hwnd:
        return True
    return window_class(hwnd) in SHELL_CLASSES and process_name(window_pid(hwnd)) == "explorer"


def _bring_back(hwnd, pid: int) -> bool:
    u, _ = api()
    if not hwnd or not u.IsWindow(hwnd) or not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd):
        return False
    if window_pid(hwnd) != pid or pid == os.getpid() or is_shell(hwnd):
        return False
    u.SetForegroundWindow(hwnd)
    t_end = time.monotonic() + 0.2
    while time.monotonic() < t_end:
        if u.GetForegroundWindow() == hwnd:
            return True
        time.sleep(0.01)
    return False


def wait_modifiers(timeout: float = 3.0) -> bool:
    """Ждёт, пока отпустят Shift, Alt, Win (Ctrl держать можно — Ctrl+V он не портит)."""
    u, _ = api()
    t_end = time.monotonic() + timeout
    while time.monotonic() < t_end:
        if not any(u.GetAsyncKeyState(vk) & 0x8000 for vk in (VK_SHIFT, VK_MENU, VK_LWIN, VK_RWIN)):
            return True
        time.sleep(0.01)
    return False


def send_ctrl_v(hwnd) -> bool:
    u, k = api()
    layout = u.GetKeyboardLayout(u.GetWindowThreadProcessId(hwnd, None)) if hwnd else None

    def sc(vk):
        return u.MapVirtualKeyExW(vk, 0, layout)  # MAPVK_VK_TO_VSC

    ev = []
    ctrl_held = bool(u.GetAsyncKeyState(VK_CONTROL) & 0x8000)
    if not ctrl_held:
        ev.append(key_input(VK_CONTROL, False, sc(VK_CONTROL)))
    ev += [key_input(VK_V, False, sc(VK_V)), key_input(VK_V, True, sc(VK_V))]
    if not ctrl_held:
        ev.append(key_input(VK_CONTROL, True, sc(VK_CONTROL)))
    sent = send_keys(u, ev)
    if sent != len(ev):  # окно выше по правам (админ) не принимает ввод: отпускаем то, что нажали
        log.warning("Ctrl+V не ушёл: SendInput принял %d из %d, код ошибки %d, окно: %s", sent, len(ev),
                    ctypes.get_last_error(), describe(hwnd))
        send_keys(u, [e for e in ev if e.u.ki.dwFlags & 0x2])
        return False
    return True


def window_title(hwnd) -> str:
    if not hwnd:
        return ""
    u, _ = api()
    buf = ctypes.create_unicode_buffer(512)
    u.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def send_enter(hwnd) -> bool:
    """Enter — отправить сообщение в чате (после вставки)."""
    u, _ = api()
    layout = u.GetKeyboardLayout(u.GetWindowThreadProcessId(hwnd, None)) if hwnd else None
    sc = u.MapVirtualKeyExW(0x0D, 0, layout)
    ev = [key_input(0x0D, False, sc), key_input(0x0D, True, sc)]
    return send_keys(u, ev) == len(ev)


class Target:
    """Окно, где начали диктовать: туда вернёмся, если фокус ушёл на рабочий стол или панель задач."""

    def __init__(self, hwnd=None):
        self.hwnd = hwnd if hwnd is not None else foreground()
        self.pid = window_pid(self.hwnd) if self.hwnd else 0


def paste(text: str, target: Target | None = None, restore_clipboard: bool = True) -> str:
    """"pasted" — Ctrl+V ушёл в окно; "copied" — вставлять некуда или клавиши не отпустили, текст в буфере."""
    if not text:
        raise ValueError("пустой текст")
    snap = None
    if restore_clipboard:
        try:
            snap = snapshot()
        except OSError as e:
            log.warning("старый буфер не снят: %s", e)
            snap = None
    if not wait_modifiers():
        log.warning("Shift/Alt/Win не отпущены за 3 с — текст оставлен в буфере")
        set_text(text, private=False)
        return "copied"
    hwnd = foreground()
    if is_shell(hwnd) and target is not None and _bring_back(target.hwnd, target.pid):
        hwnd = foreground()
    if is_shell(hwnd):
        log.info("впереди рабочий стол/панель задач (%s) — текст оставлен в буфере", describe(hwnd))
        set_text(text, private=False)  # останется для Ctrl+V вручную — пусть будет и в журнале
        return "copied"
    seq = set_text(text)
    remote = process_name(window_pid(hwnd)) in REMOTE
    if remote:
        time.sleep(REMOTE_PASTE_DELAY_S)
    if not send_ctrl_v(hwnd):
        return "copied"  # старый буфер не возвращаем: текст нужен для Ctrl+V вручную
    if snap is not None:
        time.sleep(REMOTE_RESTORE_S if remote else RESTORE_S)
        u, _ = api()
        if u.GetClipboardSequenceNumber() == seq:  # за это время никто не скопировал своё
            try:
                restore(snap)
            except OSError as e:
                log.warning("старый буфер не вернулся: %s", e)
    return "pasted"


__all__ = ["MARK", "Target", "paste", "set_text", "get_text", "snapshot", "restore", "is_shell"]
