# -*- coding: utf-8 -*-
"""Клавиша диктовки: низкоуровневый хук клавиатуры Windows (WH_KEYBOARD_LL).

RegisterHotKey (hotkey.py) не умеет ни одиночный модификатор, ни отпускание клавиши, поэтому диктовка
слушает клавиатуру хуком. Логика — в Trigger (чистый Python, проверяется тестами), Windows — в KeyHook.

Как в Hex (github.com/anomalyco/hex, MIT; src/windows/input*):
- клавиша по умолчанию — левый Alt: зажал — запись, отпустил — готово;
- нажатие Alt не глотается и доходит до программы; если пока он зажат нажата другая клавиша
  (Alt+Tab, Alt+F4, Shift для раскладки), запись отменяется, а сочетание работает как обычно;
- чтобы отпускание одиночного Alt не открыло строку меню окна, настоящее отпускание глотается и
  подменяется тремя событиями: неназначенная клавиша 0xE8 вниз-вверх и снова отпускание Alt;
- свои события помечены dwExtraInfo = MARK, и хук их пропускает.
Своё отличие: короткое касание Alt (меньше TAP_S) — не диктовка, и меню по Alt работает как раньше.
"""
from __future__ import annotations

import ctypes
import logging
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass

log = logging.getLogger("sherpa.keyhook")

MARK = 0x53485250  # «SHRP»: наши SendInput (вставка, подмена Alt) хук пропускает
MASK_KEY = 0xE8  # неназначенная клавиша: Windows видит «Alt+что-то», а не одиночный Alt
VK_ESCAPE = 0x1B
IGNORED = {MASK_KEY, 0xFF}  # служебные клавиши-заглушки чужих программ

SIDE = {0xA0: "LShift", 0xA1: "RShift", 0xA2: "LCtrl", 0xA3: "RCtrl", 0xA4: "LAlt", 0xA5: "RAlt",
        0x5B: "LWin", 0x5C: "RWin"}
GENERIC = {0xA0: "Shift", 0xA1: "Shift", 0xA2: "Ctrl", 0xA3: "Ctrl", 0xA4: "Alt", 0xA5: "Alt",
           0x5B: "Win", 0x5C: "Win"}
MOD_ORDER = ("Ctrl", "Alt", "Shift", "Win")
ALT_WIN = {0xA4, 0xA5, 0x5B, 0x5C}  # их одиночное отпускание открывает меню / «Пуск»
SIDE_RU = {"LShift": "Левый Shift", "RShift": "Правый Shift", "LCtrl": "Левый Ctrl", "RCtrl": "Правый Ctrl",
           "LAlt": "Левый Alt", "RAlt": "Правый Alt", "LWin": "Левый Win", "RWin": "Правый Win"}

KEYS = {"Space": 0x20, "Enter": 0x0D, "Tab": 0x09, "Esc": 0x1B, "Backspace": 0x08, "Pause": 0x13,
        "ScrollLock": 0x91, "CapsLock": 0x14, "Insert": 0x2D, "Delete": 0x2E, "Home": 0x24, "End": 0x23,
        "PgUp": 0x21, "PgDn": 0x22, "Left": 0x25, "Up": 0x26, "Right": 0x27, "Down": 0x28, "Apps": 0x5D,
        **{chr(c): c for c in range(ord("A"), ord("Z") + 1)}, **{str(d): 0x30 + d for d in range(10)},
        **{f"F{i}": 0x6F + i for i in range(1, 25)}, **{f"Num{d}": 0x60 + d for d in range(10)}}
KEY_NAMES = {v: k for k, v in KEYS.items()}
# без модификатора сломали бы набор текста
NEED_MOD = {KEYS[k] for k in ("Space", "Enter", "Tab", "Esc", "Backspace", "Delete", "Home", "End", "PgUp",
                              "PgDn", "Left", "Up", "Right", "Down")} | set(range(0x30, 0x3A)) | \
    set(range(0x41, 0x5B)) | set(range(0x60, 0x6A)) | set(range(0xBA, 0xC1)) | set(range(0xDB, 0xE0))

DEFAULT = "LAlt"


@dataclass(frozen=True)
class KeySpec:
    """Одиночный модификатор (mods пусто, vk — 0xA4 и т.п. с учётом стороны) или сочетание:
    модификаторы без стороны + обычная клавиша."""

    mods: frozenset
    vk: int

    @property
    def solo(self) -> bool:
        return not self.mods and self.vk in SIDE

    def __str__(self) -> str:
        if self.solo:
            return SIDE[self.vk]
        name = KEY_NAMES.get(self.vk, f"VK{self.vk:02X}")
        return "+".join([m for m in MOD_ORDER if m in self.mods] + [name])

    def human(self) -> str:
        return SIDE_RU[SIDE[self.vk]] if self.solo else str(self)


def parse(text: str) -> KeySpec:
    """'LAlt' / 'Ctrl+Alt+D' / 'F9' → KeySpec. ValueError — не понял или клавиша сломает набор текста."""
    parts = [p for p in text.replace(" ", "").split("+") if p]
    if not parts:
        raise ValueError("пустая клавиша")
    if len(parts) == 1:
        side = {v.lower(): k for k, v in SIDE.items()}.get(parts[0].lower())
        if side is not None:
            return KeySpec(frozenset(), side)
    mods = set()
    for p in parts[:-1]:
        m = next((x for x in MOD_ORDER if x.lower() == p.lower()), None)
        if m is None:
            raise ValueError(f"не понял модификатор «{p}»")
        mods.add(m)
    last = parts[-1]
    vk = next((v for k, v in KEYS.items() if k.lower() == last.lower()), None)
    if vk is None and last.upper().startswith("VK"):
        try:
            vk = int(last[2:], 16)
        except ValueError:
            vk = None
    if vk is None or vk in SIDE:
        raise ValueError(f"не понял клавишу «{last}»")
    if (not mods or mods == {"Shift"}) and vk in NEED_MOD:
        raise ValueError(f"«{text}» мешала бы печатать — добавь Ctrl, Alt или Win")
    return KeySpec(frozenset(mods), vk)


def safe_parse(text) -> KeySpec:
    try:
        return parse(str(text))
    except ValueError:
        return parse(DEFAULT)


class Trigger:
    """Состояния клавиши диктовки. key() зовёт поток хука на каждое нажатие и отпускание и получает,
    что сделать с событием: "pass" — пропустить, "swallow" — проглотить, "mask" — проглотить
    отпускание Alt/Win и подменить его (KeyHook). Действия start / finish / cancel уходят в emit.

    mode "hold": зажал — запись, отпустил — готово; "toggle": нажал — запись, нажал ещё раз — готово
    (Esc во время записи — отмена)."""

    TAP_S = 0.3  # одиночный модификатор короче — просто касание (меню по Alt), не диктовка
    HOLD_THROUGH_S = 1.0  # «держать сквозь клавиши»: после стольких секунд другие клавиши не отменяют запись
    CONFIRM_S = 3.0  # второй Esc ждём столько

    # Действия в emit: start, finish; cancel — отмена Esc; chord — запись прервало сочетание (Alt+Tab):
    # длинную запись диктовка не выбрасывает, а кладёт текст в буфер; confirm — первый Esc длинной записи

    def __init__(self, spec: KeySpec, mode: str, emit):
        self.spec, self.mode, self.emit = spec, mode, emit
        self.state = "idle"  # held — зажата и пишет; locked — toggle, отпущена и пишет; closing — ждём отпускания
        self.down: set[int] = set()
        self.dirty = False  # сочетание отменило запись: ждём, пока отпустят клавишу
        self.press_t = 0.0
        self.mask_vks: set[int] = set()  # Alt/Win, чьё отпускание надо подменить
        self.k_swallowed = False  # нажатие основной клавиши сочетания проглочено — проглотим и отпускание
        self.revision = 0  # счётчик своего ввода пользователя: вставка склеивается с прошлой, пока он не менялся
        self.enabled = True
        self.hold_through = False
        self.confirm_long_s: float | None = 10.0  # отмена записи длиннее — только вторым Esc; None — сразу
        self.esc_at = -1e9
        self.esc_block_until = 0.0  # после вставки ждём Enter: Esc в это время отменяет отправку, а не уходит в чат
        self.capture_cb = None  # режим «назначить клавишу»
        self._cap_mods: set[int] = set()
        self._cap_other = False
        self.lock = threading.RLock()

    # --- настройка из главного потока ---
    def configure(self, spec: KeySpec, mode: str) -> None:
        with self.lock:
            self.abort()
            self.spec, self.mode = spec, mode

    def abort(self) -> None:
        """Запись кончилась сама (60 с, ошибка): клавишу ещё держат — ждём отпускания, не начинаем новую."""
        with self.lock:
            if self.state == "idle":
                return
            if self.spec.solo and self.spec.vk in self.down:
                self.dirty = True
                if self.spec.vk in ALT_WIN:
                    self.mask_vks.add(self.spec.vk)
            self.state = "idle"

    def capture(self, cb) -> None:
        """Следующее нажатие не доходит до программ, а становится новой клавишей: cb(KeySpec | None | str).
        None — Esc (отмена), str — ошибка."""
        with self.lock:
            self.abort()
            self.capture_cb = cb
            self._cap_mods, self._cap_other = set(), False

    def end_capture(self) -> None:
        with self.lock:
            self.capture_cb = None

    def _captured(self, result) -> None:
        cb, self.capture_cb = self.capture_cb, None
        if cb:
            cb(result)

    # --- события из хука ---
    def key(self, vk: int, down: bool, t: float) -> str:
        if vk in IGNORED:  # такую же подмену Alt делают Hex, PowerToys, AutoHotkey — это не нажатие
            return "pass"
        with self.lock:
            repeat = down and vk in self.down
            if down:
                self.down.add(vk)
            else:
                self.down.discard(vk)
            if self.capture_cb is not None:
                return self._capture(vk, down, repeat)
            if not down and vk in self.mask_vks:
                self.mask_vks.discard(vk)
                self._release_main(vk, t)
                return "mask"
            if not self.enabled:
                return "pass"
            if self.spec.solo:
                return self._solo(vk, down, repeat, t)
            return self._combo(vk, down, repeat, t)

    def release_lost(self, t: float) -> None:
        """Отпускание не пришло (хук пропустил событие): главный поток увидел по GetAsyncKeyState."""
        with self.lock:
            self.down.discard(self.spec.vk)
            if self.state == "held":
                self._release_main(self.spec.vk, t)

    def _release_main(self, vk: int, t: float) -> None:
        if vk != self.spec.vk:
            return
        if self.state == "held":
            if self.mode == "toggle":
                self.state = "locked"
            else:
                self.state = "idle"
                self.emit("finish" if t - self.press_t >= self.TAP_S else "cancel")
        elif self.state == "closing":
            self.state = "idle"
        self.dirty = False

    def _other(self, vk: int, down: bool, repeat: bool, t: float) -> str:
        if not down or repeat:
            return "pass"
        self.revision += 1
        if self.state == "held":
            if self.hold_through and self.mode == "hold" and t - self.press_t >= self.HOLD_THROUGH_S:
                return "pass"  # держат давно — значит, нарочно: клавиша работает, запись идёт дальше
            self.state = "idle"
            self.dirty = True
            self.mask_vks.discard(self.spec.vk)
            self.emit("cancel" if vk == VK_ESCAPE else "chord")  # Alt+Tab и т.п. — сочетание, не диктовка
        elif self.state == "locked" and vk == VK_ESCAPE:
            long = self.confirm_long_s is not None and t - self.press_t >= self.confirm_long_s
            if long and t - self.esc_at > self.CONFIRM_S:
                self.esc_at = t
                self.emit("confirm")
                return "swallow"
            self.state = "idle"
            self.emit("cancel")
            return "swallow"
        elif vk == VK_ESCAPE and t < self.esc_block_until:
            self.esc_block_until = 0.0
            return "swallow"
        return "pass"

    def _solo(self, vk: int, down: bool, repeat: bool, t: float) -> str:
        T = self.spec.vk
        if vk != T:
            return self._other(vk, down, repeat, t)
        if down:
            if repeat:
                return "pass"
            if self.state == "locked":
                self.state = "closing"
                self.emit("finish")
                if T in ALT_WIN:
                    self.mask_vks.add(T)
            elif self.state == "idle" and not self.dirty and not (self.down - {T}):
                self.state = "held"
                self.press_t = t
                self.emit("start")
            return "pass"
        # отпускание
        if self.state == "held":
            tap = t - self.press_t < self.TAP_S
            self._release_main(vk, t)
            if T in ALT_WIN and not (tap and self.mode == "hold"):
                return "mask"
            return "pass"
        self._release_main(vk, t)
        return "pass"

    def _mods_now(self) -> set:
        return {GENERIC[v] for v in self.down if v in GENERIC}

    def _combo(self, vk: int, down: bool, repeat: bool, t: float) -> str:
        K = self.spec.vk
        if vk in GENERIC:  # модификаторы сочетания сами по себе ничего не делают
            if down and not repeat and self.state == "held":
                return self._other(vk, down, repeat, t)
            return "pass"
        if vk != K:
            return self._other(vk, down, repeat, t)
        if down:
            if repeat:
                return "swallow" if self.k_swallowed else "pass"
            others = {v for v in self.down if v not in GENERIC and v != K}
            if self._mods_now() != set(self.spec.mods) or others:
                return "pass"
            self.k_swallowed = True
            self.mask_vks |= self.down & ALT_WIN  # Alt отпустят без «своей» клавиши — меню не нужно
            if self.state == "locked":
                self.state = "closing"
                self.emit("finish")
            elif self.state == "idle":
                self.state = "held"
                self.press_t = t
                self.emit("start")
            return "swallow"
        swallowed, self.k_swallowed = self.k_swallowed, False
        if self.state in ("held", "closing"):
            self._release_main(vk, t)
        return "swallow" if swallowed else "pass"

    def _capture(self, vk: int, down: bool, repeat: bool) -> str:
        if down:
            if repeat:
                return "swallow"
            if vk in SIDE:
                self._cap_mods.add(vk)
                return "swallow"
            self._cap_other = True
            mods = {GENERIC[v] for v in self._cap_mods if v in self.down}
            if vk == VK_ESCAPE and not mods:
                self._captured(None)
                return "swallow"
            spec = KeySpec(frozenset(mods), vk)
            try:
                spec = parse(str(spec))
            except ValueError as e:
                self._captured(str(e))
                return "swallow"
            self._captured(spec)
            return "swallow"
        if vk in SIDE and not self._cap_other and self._cap_mods == {vk}:
            self._captured(KeySpec(frozenset(), vk))  # нажали и отпустили один модификатор
        elif not (self.down & set(SIDE)):  # отпустили всё, ничего не выбрав, — начинаем заново
            self._cap_mods, self._cap_other = set(), False
        return "swallow"


# ---------------- Windows ----------------

WH_KEYBOARD_LL = 13
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x100, 0x101, 0x104, 0x105
WM_QUIT, WM_APP = 0x0012, 0x8000
LLKHF_EXTENDED, LLKHF_INJECTED = 0x01, 0x10
INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP = 0x1, 0x2
LRESULT = ctypes.c_ssize_t


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


def _user32():
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
    u.SetWindowsHookExW.restype = wintypes.HHOOK
    u.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
    u.CallNextHookEx.restype = LRESULT
    u.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
    u.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    u.SendInput.restype = wintypes.UINT
    u.GetAsyncKeyState.argtypes = [ctypes.c_int]
    u.GetAsyncKeyState.restype = ctypes.c_short
    u.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    return u


def key_input(vk: int, up: bool, scan: int = 0, extended: bool = False) -> INPUT:
    flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if extended else 0)
    return INPUT(INPUT_KEYBOARD, _INPUTUNION(ki=KEYBDINPUT(vk, scan, flags, 0, MARK)))


def send_keys(user32, events: list[INPUT]) -> int:
    arr = (INPUT * len(events))(*events)
    return user32.SendInput(len(events), arr, ctypes.sizeof(INPUT))


def key_down_now(vk: int) -> bool:
    try:
        return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)
    except AttributeError:
        return False


class KeyHook:
    """Поток с хуком клавиатуры и своей очередью сообщений. ok — хук стоит."""

    REARM_S = 120  # Windows молча снимает хук, если он раз за разом отвечает дольше LowLevelHooksTimeout

    def __init__(self, trigger: Trigger):
        self.trigger = trigger
        self.ok = False
        self._tid = None
        self._hook = None
        self._proc = HOOKPROC(self._cb)  # ссылка обязана жить, пока стоит хук
        self._ready = threading.Event()
        self.user32 = None
        self.rearmed_at = time.monotonic()
        self.events = 0  # сколько нажатий видел хук — по нему отличаем «хук мёртв» от «никто не нажимал»
        self.hook_errors = 0
        self._last_ok: bool | None = None
        self._thread =threading.Thread(target=self._run, daemon=True, name="keyhook")
        self._thread.start()
        self._ready.wait(2)

    def _install(self) -> None:
        if self._hook:
            self.user32.UnhookWindowsHookEx(self._hook)
        self._hook = self.user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._proc, None, 0)
        err = ctypes.get_last_error() if not self._hook else 0
        self.ok = bool(self._hook)
        self.rearmed_at = time.monotonic()
        if self.ok != self._last_ok:  # пишем только перемены: раз в 2 минуты хук ставится заново
            self._last_ok = self.ok
            if self.ok:
                log.info("хук клавиатуры стоит")
            else:
                log.error("хук клавиатуры не встал: SetWindowsHookEx вернул ошибку %d", err)

    def _run(self) -> None:
        try:
            self.user32 = _user32()
            k32 = ctypes.windll.kernel32
        except (AttributeError, OSError) as e:  # не Windows
            log.error("хук клавиатуры: нет user32/kernel32 (%s)", e)
            self._ready.set()
            return
        self._tid = k32.GetCurrentThreadId()
        self._install()
        self._ready.set()
        msg = wintypes.MSG()
        while self.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_APP:
                self._install()
        if self._hook:
            self.user32.UnhookWindowsHookEx(self._hook)
        self.ok = False

    def _cb(self, code, wparam, lparam):
        try:
            if code == 0:
                self.events += 1
                k = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if not (k.flags & LLKHF_INJECTED and k.dwExtraInfo == MARK):
                    vk, scan = k.vkCode, k.scanCode
                    if not (vk == 0xA2 and scan == 0x21D):  # AltGr подкидывает ненастоящий левый Ctrl
                        down = wparam in (WM_KEYDOWN, WM_SYSKEYDOWN)
                        what = self.trigger.key(vk, down, time.monotonic())
                        if what == "swallow":
                            return 1
                        if what == "mask":
                            ev = [key_input(MASK_KEY, False), key_input(MASK_KEY, True),
                                  key_input(vk, True, scan, bool(k.flags & LLKHF_EXTENDED))]
                            if send_keys(self.user32, ev) == len(ev):
                                return 1
        except Exception as e:  # noqa: BLE001 — исключение в хуке нельзя выпускать: клавиатура встанет
            self.hook_errors += 1
            if self.hook_errors <= 3:  # первые три с трейсбэком, дальше не засоряем журнал и не тормозим хук
                log.error("исключение в хуке клавиатуры", exc_info=(type(e), e, e.__traceback__))
        return self.user32.CallNextHookEx(None, code, wparam, lparam)

    def rearm(self) -> None:
        if self._tid:
            self.user32.PostThreadMessageW(self._tid, WM_APP, 0, 0)

    def stop(self) -> None:
        if self._tid:
            self.user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
