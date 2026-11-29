# -*- coding: utf-8 -*-
"""Монитор голоса: бегущие полоски по громкости микрофона и живой текст, пока идёт диктовка.

Level — громкость куска записи 0..1 с автоподстройкой под микрофон и комнату (как auto-level в Hex:
пик быстро растёт и медленно спадает, «тишина комнаты» быстро падает и медленно растёт).
Bars — полоски на любом Canvas (окошко диктовки, облачко пса).
Indicator — окошко-таблетка внизу экрана: поверх всех окон, клики проходят насквозь, фокус не забирает
(иначе Ctrl+V ушёл бы в него, а не в программу, где курсор).
"""
from __future__ import annotations

import ctypes
import math
import time
import tkinter as tk
import tkinter.font as tkfont
from collections import deque
from ctypes import wintypes

import numpy as np
from PIL import Image, ImageDraw, ImageTk

from .voice_ui import C, SS, UI, UI_SB, _mix, _rgb, _shrink

PLATE = "#1C2836"
PLATE_KEY = "#010203"


class Level:
    """dBFS куска → 0..1. Сглаживание: атака 35 мс, спад 95 мс."""

    def __init__(self):
        self.peak, self.room, self.value = -30.0, -55.0, 0.0
        self.t = time.monotonic()

    @staticmethod
    def dbfs(pcm: bytes) -> float:
        x = np.frombuffer(pcm[: len(pcm) - len(pcm) % 2], dtype=np.int16).astype(np.float32)
        if not len(x):
            return -120.0
        x -= x.mean()
        rms = math.sqrt(float((x * x).mean())) / 32768.0
        return 20 * math.log10(rms + 1e-6)

    def feed(self, pcm: bytes, now: float | None = None) -> float:
        now = time.monotonic() if now is None else now
        dt = max(0.001, min(0.5, now - self.t))
        self.t = now
        db = self.dbfs(pcm)
        self.peak = db if db > self.peak else self.peak + (db - self.peak) * min(1.0, dt / 3.0)
        self.room = db if db < self.room else self.room + (db - self.room) * min(1.0, dt / 6.0)
        self.room = max(self.room, -60.0)
        span = max(16.0, self.peak - self.room)
        target = min(1.0, max(0.0, (db - self.room - 4.0) / (span - 4.0)))
        tau = 0.035 if target > self.value else 0.095
        self.value += (target - self.value) * (1 - math.exp(-dt / tau))
        return self.value


class ChunkReader:
    """Новые куски Recorder.chunks с прошлого раза (не дольше последних 60 мс)."""

    def __init__(self, rec):
        self.rec, self.i = rec, 0

    def read(self) -> bytes:
        ch = self.rec.chunks
        if self.i > len(ch):  # запись началась заново
            self.i = 0
        new, self.i = ch[self.i :], len(ch)
        data = b"".join(new)
        return data[-1920:]  # 60 мс при 16 кГц


class Bars:
    """n полосок по центру линии: новая громкость входит справа, старые бегут влево и тускнеют."""

    def __init__(self, canvas: tk.Canvas, x: int, y: int, w: int, h: int, n: int, color: str, bg: str,
                 bar_w: int = 3):
        self.cv, self.x, self.y, self.w, self.h, self.n = canvas, x, y, w, h, n
        self.hist = deque([0.0] * n, maxlen=n)
        step = w / n
        self.items = []
        for i in range(n):
            fade = 0.65 * (1 - i / max(1, n - 1)) ** 1.6  # левые — бледнее
            col = "#%02x%02x%02x" % _mix(color, bg, fade)
            bx = x + i * step + (step - bar_w) / 2
            self.items.append((canvas.create_rectangle(bx, y + h / 2 - 1, bx + bar_w, y + h / 2 + 1, fill=col,
                                                       width=0, tags="bars"), bx, bar_w))

    def push(self, level: float) -> None:
        self.hist.append(level)
        self._draw()

    def wave(self, phase: float) -> None:
        """Распознаёт: тихая бегущая волна вместо голоса."""
        for i in range(self.n):
            self.hist[i] = 0.12 + 0.1 * (1 + math.sin(phase * 6 - i * 0.45))
        self._draw()

    def clear(self) -> None:
        for i in range(self.n):
            self.hist[i] = 0.0
        self._draw()

    def _draw(self) -> None:
        mid = self.y + self.h / 2
        for (item, bx, bw), v in zip(self.items, self.hist):
            hh = max(2.0, v * self.h) / 2
            self.cv.coords(item, bx, mid - hh, bx + bw, mid + hh)


def _plate(w: int, h: int, r: int) -> ImageTk.PhotoImage:
    big = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
    ImageDraw.Draw(big).rounded_rectangle((0, 0, w * SS - 1, h * SS - 1), r * SS, fill=PLATE)
    sm = _shrink(big, (w, h))
    out = Image.new("RGB", (w, h), _rgb(PLATE_KEY))
    out.paste(sm.convert("RGB"), (0, 0), sm.getchannel("A").point(lambda a: 255 if a >= 110 else 0))
    return ImageTk.PhotoImage(out)


def work_area():
    try:
        r = wintypes.RECT()
        ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)
        if r.right > r.left:
            return r.left, r.top, r.right, r.bottom
    except Exception:  # noqa: BLE001
        pass
    return 0, 0, 1920, 1040


WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW, WS_EX_LAYERED, WS_EX_NOACTIVATE = (
    0x8, 0x20, 0x80, 0x80000, 0x08000000)
GWL_EXSTYLE = -20
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x1, 0x2, 0x10
HWND_TOPMOST = -1


class Indicator(tk.Toplevel):
    """Таблетка внизу по центру экрана. Окно всё время «показано», а прячется прозрачностью и уводом
    за край: так Windows ни разу не делает его активным (показ окна может отнять фокус)."""

    W = 360
    BAR_H = 40
    TEXT_H = 20
    N_BARS = 30
    GAP = 12  # над панелью задач

    def __init__(self, master):
        super().__init__(master)
        self.overrideredirect(True)
        self.configure(bg=PLATE_KEY)
        self.wm_attributes("-transparentcolor", PLATE_KEY)
        self.attributes("-alpha", 0.0)
        self.attributes("-topmost", True)  # Tk сам помнит «поверх всех»: голый Win32-флаг он может сбросить
        self.geometry(f"{self.W}x{self.BAR_H}+-10000+-10000")
        self.cv = tk.Canvas(self, bg=PLATE_KEY, highlightthickness=0, bd=0, width=self.W, height=self.BAR_H)
        self.cv.pack(fill="both", expand=True)
        self.font = tkfont.Font(self, family=UI, size=9)
        self.plates: dict = {}
        self.plate_id = self.cv.create_image(0, 0, anchor="nw")
        self.dot = self.cv.create_oval(16, 15, 26, 25, fill=C["red"], width=0)
        self.timer = self.cv.create_text(self.W - 16, self.BAR_H / 2, text="", fill="#9AABBE",
                                         font=(UI_SB, 9), anchor="e")
        self.label = self.cv.create_text(16, self.BAR_H / 2, text="", fill="#FFFFFF", font=(UI_SB, 9),
                                         anchor="w")
        self.text_id = self.cv.create_text(16, self.BAR_H + 4, text="", fill="#C9D6E3", font=self.font,
                                           anchor="nw")
        self.bars = Bars(self.cv, 36, 8, self.W - 36 - 84, self.BAR_H - 16, self.N_BARS, C["glow"], PLATE)
        self.mode = "hidden"  # rec / busy / done
        self.reader: ChunkReader | None = None
        self.level = Level()
        self.t0 = 0.0
        self.live = ""
        self.job = None
        self.hide_job = None
        self.h = 0
        self.ticks = 0
        self.update_idletasks()
        self._styles()
        self.deiconify()

    def _styles(self) -> None:
        try:
            u = ctypes.windll.user32
            hwnd = u.GetAncestor(self.winfo_id(), 2)  # GA_ROOT: рамка Tk вокруг холста
            u.GetWindowLongW.restype = ctypes.c_long
            ex = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
            u.SetWindowLongW(hwnd, GWL_EXSTYLE,
                             ex | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT | WS_EX_LAYERED
                             | WS_EX_TOPMOST)
            self.hwnd = hwnd
        except Exception:  # noqa: BLE001 — не Windows
            self.hwnd = None

    def _topmost(self) -> None:
        if self.hwnd:
            ctypes.windll.user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                                              SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE)

    # --- раскладка ---
    def _layout(self) -> None:
        h = self.BAR_H + (self.TEXT_H if self.live and self.mode in ("rec", "busy") else 0)
        if h not in self.plates:
            self.plates[h] = _plate(self.W, h, 14 if h == self.BAR_H else 16)
        self.cv.itemconfig(self.plate_id, image=self.plates[h])
        self.cv.config(height=h)
        left, _, right, bottom = work_area()
        x = (left + right - self.W) // 2
        y = bottom - h - self.GAP
        if h != self.h or self.mode != "hidden":
            self.geometry(f"{self.W}x{h}+{x}+{y}")
        self.h = h

    def _fit_text(self, text: str) -> str:
        room = self.W - 32
        if self.font.measure(text) <= room:
            return text
        lo, hi = 0, len(text)
        while lo < hi:  # самый длинный хвост, который влезает
            mid = (lo + hi) // 2
            if self.font.measure("…" + text[mid:]) <= room:
                hi = mid
            else:
                lo = mid + 1
        return "…" + text[lo:]

    # --- состояния ---
    def recording(self, rec, job=None) -> None:
        self._cancel_hide()
        self.job, self.mode, self.live = job, "rec", ""
        self.reader = ChunkReader(rec)
        self.level = Level()
        self.t0 = time.monotonic()
        self.cv.itemconfig(self.dot, state="normal", fill=C["red"])
        self.cv.itemconfig(self.label, text="")
        self.cv.itemconfig(self.text_id, text="")
        self.cv.itemconfig("bars", state="normal")
        self.bars.clear()
        self._show()
        self._tick()

    def set_text(self, text: str, job=None) -> None:
        if job is not None and job is not self.job:
            return
        self.live = " ".join(text.split())
        if self.mode in ("rec", "busy"):
            self.cv.itemconfig(self.text_id, text=self._fit_text(self.live))
            self._layout()

    def note(self, text: str, job=None, seconds: float = 3.0) -> None:
        """Подсказка оранжевым в строке текста (запись идёт дальше), потом снова живой текст."""
        if (job is not None and job is not self.job) or self.mode not in ("rec", "busy"):
            return
        saved = self.live
        self.live = text
        self.cv.itemconfig(self.text_id, text=self._fit_text(text), fill="#FFC46B")
        self._layout()

        def back():
            if self.live == text:
                self.live = saved
            self.cv.itemconfig(self.text_id, text=self._fit_text(self.live), fill="#C9D6E3")
            self._layout()

        self.after(int(seconds * 1000), back)

    def busy(self, job=None) -> None:
        if job is not None and job is not self.job:
            return
        self.mode = "busy"
        self.cv.itemconfig(self.dot, fill=C["glow"])
        self.cv.itemconfig(self.timer, text="распознаю")
        self._layout()

    def done(self, text: str, ok: bool = True, seconds: float = 1.2, job=None) -> None:
        if job is not None and job is not self.job:
            return
        self.mode = "done"
        self.live = ""
        self.cv.itemconfig("bars", state="hidden")
        self.cv.itemconfig(self.dot, state="hidden")
        self.cv.itemconfig(self.timer, text="")
        self.cv.itemconfig(self.text_id, text="")
        self.cv.itemconfig(self.label, text=("✓ " if ok else "") + text, fill="#FFFFFF" if ok else "#FF8A8E")
        self._layout()
        self._show()
        self._cancel_hide()
        self.hide_job = self.after(int(seconds * 1000), self.hide)

    def hide(self, job=None) -> None:
        if job is not None and job is not self.job:
            return
        self._cancel_hide()
        self.mode = "hidden"
        self.attributes("-alpha", 0.0)
        self.geometry(f"+-10000+-10000")

    def _show(self) -> None:
        self._layout()
        self._topmost()
        self.attributes("-alpha", 0.94)

    def _cancel_hide(self) -> None:
        if self.hide_job is not None:
            self.after_cancel(self.hide_job)
            self.hide_job = None

    def _tick(self) -> None:
        self.ticks += 1
        if self.ticks % 15 == 0 and self.mode in ("rec", "busy"):
            self._topmost()  # другие окна «поверх всех» (в т.ч. свои) могли встать выше — поднимаем снова
        if self.mode == "rec":
            self.bars.push(self.level.feed(self.reader.read()) if self.reader else 0.0)
            sec = time.monotonic() - self.t0
            self.cv.itemconfig(self.timer, text=f"{int(sec) // 60}:{int(sec) % 60:02d}")
            on = int(sec * 2) % 2 == 0
            self.cv.itemconfig(self.dot, fill=C["red"] if on else "#7A2A30")
        elif self.mode == "busy":
            self.bars.wave(time.monotonic())
        else:
            return
        self.after(33, self._tick)
