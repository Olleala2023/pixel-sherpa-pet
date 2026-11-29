# -*- coding: utf-8 -*-
"""Диктовка: зажал клавишу (по умолчанию левый Alt) — говоришь — отпустил, и текст встаёт под курсор
в любой программе. Идея и приёмы — из Hex (github.com/anomalyco/hex, MIT), распознаёт наш мозг (GigaAM).

Клавиша — keyhook.py (поток хука → queue), запись и живое распознавание — Recorder и LiveUpload из voice.py,
монитор голоса — meter.Indicator, обработка текста — postprocess.py, вставка — paste.py (в фоне, по одной).
Новая диктовка не ждёт, пока вставится прошлая: каждая — своя Job, вставки идут по очереди.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
import tkinter as tk

from . import keyhook, paste, postprocess
from .voice import MAX_REC_S, LiveUpload, Recorder, _Worker, err_text
from .voice_ui import C, UI, UI_SB, CardWindow, LinkButton, Panel, PillButton, clipboard_keys

log = logging.getLogger("sherpa.dictation")

SHOW_AFTER_S = 0.25  # окошко не мигает от касаний Alt и Alt+Tab
JOIN_S = 600  # следующая диктовка в то же окно без своего ввода между ними — через пробел
MIN_REC_S = 0.35
RESCUE_S = 10.0  # запись длиннее случайным сочетанием не выбрасывается; Esc — только вторым нажатием
ENTER_WAIT_S = 0.7  # пауза перед Enter в чате: успеть нажать Esc

MODES = {"hold": "Держать и говорить", "toggle": "Нажать — говорить — нажать"}
RIVALS = {"hex.exe": "Hex"}  # программы диктовки, у которых по умолчанию тоже левый Alt


def rival_running() -> str | None:
    import subprocess

    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, timeout=10,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    text = out.decode("cp866", "replace").lower()
    return next((name for exe, name in RIVALS.items() if f'"{exe}"' in text), None)


def options(p: dict, chat: bool) -> postprocess.Options:
    return postprocess.Options(
        clean=bool(p.get("dictation_clean", True)), commands=bool(p.get("dictation_commands", True)),
        symbols=bool(p.get("dictation_symbols", True)), words=postprocess.parse_words(p.get("dictation_words", "")),
        chat=chat, no_period=bool(p.get("dictation_chat_noperiod")), lower=bool(p.get("dictation_chat_lower")))


class Job:
    def __init__(self):
        self.rec = Recorder()
        self.live: LiveUpload | None = None
        self.target: paste.Target | None = None
        self.t0 = time.monotonic()
        self.shown = False


class Dictation:
    def __init__(self, pet, client):
        self.pet, self.client = pet, client
        self.q: queue.Queue = queue.Queue()
        self.trigger = keyhook.Trigger(keyhook.safe_parse(pet.prefs.get("dictation_key")), "hold", self.q.put)
        self.hook = keyhook.KeyHook(self.trigger)
        self.worker = _Worker(pet.root)
        self.job: Job | None = None  # идёт запись
        self.ind = None
        self.last_text = ""
        self.last_paste = None  # (hwnd, revision, время) прошлой вставки — для склейки через пробел
        self._paste_lock = threading.Lock()
        self._lost = 0
        self._key_seen = False  # хук хоть раз получил нажатие
        self._silent = False  # за период хук не получил ни одного нажатия — уже сказали в журнал
        self._events_at_rearm = 0
        self.apply_prefs()
        log.info("диктовка загружена: клавиша %s, режим %s, включена: %s, хук стоит: %s", self.spec.human(),
                 self.trigger.mode, self.trigger.enabled, self.hook.ok)
        self._poll()
        pet.root.after(3000, self._check_hook)
        pet.root.after(8000, self.check_rivals)

    def status(self) -> str:
        """Живое состояние для отчёта поддержки."""
        h, t = self.hook, self.trigger
        return (f"клавиша {self.spec.human()}, режим {t.mode}, включена {t.enabled}, хук стоит {h.ok}, "
                f"нажатий хук видел {h.events}, ошибок в хуке {h.hook_errors}, состояние триггера {t.state}, "
                f"идёт запись {self.job is not None}")

    def _check_hook(self) -> None:
        if self.trigger.enabled and not self.hook.ok:
            log.error("диктовка включена, но хук клавиатуры не встал")
            self.pet._say("Диктовка не слышит клавиатуру", "меню пса → «Отчёт для поддержки…» и пришлите файл", 20.0)

    @property
    def ok(self) -> bool:
        return self.hook.ok

    @property
    def spec(self) -> keyhook.KeySpec:
        return self.trigger.spec

    def indicator(self):
        if self.ind is None or not self.ind.winfo_exists():
            from .meter import Indicator

            self.ind = Indicator(self.pet.root)
        return self.ind

    def apply_prefs(self) -> None:
        """Клавиша, режим и надёжность — из pet.prefs (обработка текста читается при каждой диктовке)."""
        p = self.pet.prefs
        self.cancel()
        mode = p.get("dictation_mode", "hold")
        self.trigger.configure(keyhook.safe_parse(p.get("dictation_key")), mode if mode in MODES else "hold")
        self.trigger.enabled = bool(p.get("dictation", True))
        self.trigger.hold_through = bool(p.get("dictation_hold_through"))
        self.trigger.confirm_long_s = RESCUE_S if p.get("dictation_rescue", True) else None

    # --- Hex на той же клавише: диктовали бы обе программы сразу ---
    def check_rivals(self) -> None:
        if not (self.trigger.enabled and self.spec.solo and self.spec.vk == 0xA4):
            return
        self.worker.run(rival_running, self._on_rival, lambda e: None)

    def _on_rival(self, name: str | None) -> None:
        log.info("соперник за клавишу: %s", name or "не найден")
        if name:
            self.pet._say(f"{name} тоже слушает левый Alt", "закрой его или назначь Шерпе другую клавишу: "
                                                             "меню → «Диктовка…»", 20.0)

    # --- главный поток ---
    def _poll(self) -> None:
        acts = {"start": self._start, "finish": self._finish, "cancel": self.cancel, "chord": self._chord,
                "confirm": self._confirm}
        try:
            while True:
                act = self.q.get_nowait()
                log.info("клавиша: %s", act)
                acts[act]()
        except queue.Empty:
            pass
        job = self.job
        if job is not None:
            sec = time.monotonic() - job.t0
            if not job.shown and (sec >= SHOW_AFTER_S or self.trigger.mode == "toggle"):
                job.shown = True
                self.indicator().recording(job.rec, job)
                if self.pet.voice_pose is None:
                    self.pet.voice_pose = "look"
            if sec >= MAX_REC_S:
                self.trigger.abort()
                self._finish()
        self._watchdog()
        self.pet.root.after(30, self._poll)

    def _watchdog(self) -> None:
        tr = self.trigger
        if not self._key_seen and self.hook.events:
            self._key_seen = True
            log.info("хук получил первое нажатие клавиши в системе")
        if tr.state == "held" and tr.spec.solo:  # хук пропустил отпускание — видим по состоянию клавиши
            self._lost = 0 if keyhook.key_down_now(tr.spec.vk) else self._lost + 1
            if self._lost >= 4:
                self._lost = 0
                tr.release_lost(time.monotonic())
        elif tr.state == "idle" and self.job is None and time.monotonic() - self.hook.rearmed_at > self.hook.REARM_S:
            n = self.hook.events
            if n == self._events_at_rearm:  # две минуты тишины: либо никто не печатал, либо хук мёртв
                if not self._silent:
                    self._silent = True
                    log.warning("хук не получил ни одного нажатия за %d с (всего за запуск: %d)", self.hook.REARM_S, n)
            else:
                if self._silent:
                    log.info("хук снова получает нажатия")
                self._silent = False
            self._events_at_rearm = n
            self.hook.rearm()  # Windows могла тихо снять хук — ставим заново
            self.hook.rearmed_at = time.monotonic()

    def _busy_elsewhere(self) -> bool:
        b, vw = self.pet.bubble, self.pet.voice_window
        if b is not None and b.winfo_exists() and b.recording:
            return True
        return bool(vw is not None and vw.winfo_exists() and getattr(getattr(vw, "rec", None), "active", False))

    def _start(self) -> None:
        if self.job is not None or self._busy_elsewhere():
            self.trigger.abort()
            return
        job = Job()
        try:
            job.target = paste.Target()
            job.rec.start()
        except Exception as e:  # noqa: BLE001
            log.error("запись не началась: %s", err_text(e), exc_info=(type(e), e, e.__traceback__))
            self.trigger.abort()
            self.indicator().done(err_text(e), ok=False, seconds=4)
            return
        self.job = job
        log.info("запись пошла, окно: %s", paste.describe(job.target.hwnd))
        job.live = LiveUpload(self.client, job.rec,
                              lambda t, j=job: self.worker.post(lambda a: self._on_live(*a), (j, t)))

    def _on_live(self, job: Job, text: str) -> None:
        if job.shown and self.ind is not None:
            self.ind.set_text(text, job)

    def _chord(self) -> None:
        """Сочетание (Alt+Tab) прервало запись. Длинную не выбрасываем: текст ляжет в буфер."""
        job = self.job
        if job is not None and self.pet.prefs.get("dictation_rescue", True) and time.monotonic() - job.t0 >= RESCUE_S:
            self._finish(rescue=True)
        else:
            self.cancel()

    def _confirm(self) -> None:
        if self.job is not None and self.ind is not None:
            self.ind.note("Ещё раз Esc — выбросить запись", self.job)

    def cancel(self) -> None:
        job, self.job = self.job, None
        if job is None:
            return
        job.live.cancel()
        try:
            job.rec.stop()
        except Exception:  # noqa: BLE001
            pass
        if self.ind is not None:
            self.ind.hide(job)
        self._pose(None)

    def _finish(self, rescue: bool = False) -> None:
        job, self.job = self.job, None
        if job is None:
            return
        wav = job.rec.stop()
        log.info("запись кончена: %.1f с, %d байт%s", time.monotonic() - job.t0, len(wav), ", спасение" if rescue else "")
        if time.monotonic() - job.t0 < MIN_REC_S:
            job.live.cancel()
            if self.ind is not None:
                self.ind.hide(job)
            self._pose(None)
            return
        if not job.shown:
            job.shown = True
            self.indicator().recording(job.rec, job)
        self.ind.busy(job)
        self._pose("think")
        p = dict(self.pet.prefs)
        self.worker.run(lambda: self._recognize_and_paste(job, wav, p, rescue),
                        lambda res: self._done(job, res), lambda e: self._error(job, e))

    def _recognize_and_paste(self, job: Job, wav: bytes, p: dict, rescue: bool) -> tuple[str, str]:
        """Фоновый поток: итог распознавания → обработка → вставка (и Enter в чате). (что вышло, текст)."""
        r = job.live.finish(wav)
        hwnd = paste.foreground()
        if paste.is_shell(hwnd):
            hwnd = job.target.hwnd
        name, title = paste.process_name(paste.window_pid(hwnd)), paste.window_title(hwnd)
        chat = postprocess.app_matches(p.get("dictation_chat_apps", ""), name, title)
        raw = r.get("text") or ""
        text = postprocess.process(raw, options(p, chat))
        log.info("распознано %d знаков → после обработки %d; окно: %s%s", len(raw), len(text), paste.describe(hwnd),
                 ", чат" if chat else "")
        if not text:
            return "empty", ""
        if rescue:
            paste.set_text(text, private=False)
            return "rescued", text
        with self._paste_lock:
            lp = self.last_paste
            if (lp and lp[0] == job.target.hwnd and lp[1] == self.trigger.revision and time.monotonic() - lp[2] < JOIN_S
                    and not text[:1].isspace()):
                text = " " + text
            how = paste.paste(text, job.target)
            if how != "pasted":
                return how, text.strip()
            fg = paste.foreground()
            self.last_paste = (fg, self.trigger.revision, time.monotonic())
            if chat and p.get("dictation_chat_enter"):
                how = self._send(job, fg)
        return how, text.strip()

    def _send(self, job: Job, fg) -> str:
        """Enter в чате через ENTER_WAIT_S. Esc или любая своя клавиша за это время — не отправлять."""
        tr = self.trigger
        rev = tr.revision
        tr.esc_block_until = time.monotonic() + ENTER_WAIT_S + 0.1
        self.worker.post(lambda _: self.ind.done("Вставлено · отправляю… Esc — не надо", seconds=ENTER_WAIT_S + 1,
                                                 job=job), None)
        time.sleep(ENTER_WAIT_S)
        tr.esc_block_until = 0.0
        if tr.revision != rev or paste.foreground() != fg:
            return "unsent"
        return "sent" if paste.send_enter(fg) else "unsent"

    def _done(self, job: Job, res: tuple[str, str]) -> None:
        how, text = res
        log.info("итог диктовки: %s", how)
        self._pose(None)
        if text:
            self.last_text = text
        msg = {"empty": ("Не расслышал", False, 1.5), "copied": ("Текст в буфере — вставь Ctrl+V", True, 3),
               "rescued": ("Запись не пропала: текст в буфере — Ctrl+V", True, 5),
               "sent": ("Отправлено", True, 1.2), "unsent": ("Вставлено, не отправлено", True, 1.5),
               "pasted": ("Вставлено", True, 1.2)}[how]
        self.ind.done(msg[0], ok=msg[1], seconds=msg[2], job=job)

    def _error(self, job: Job, e: Exception) -> None:
        log.error("диктовка не удалась: %s", err_text(e), exc_info=(type(e), e, e.__traceback__))
        self._pose(None)
        self.ind.done(err_text(e), ok=False, seconds=5, job=job)

    def _pose(self, pose) -> None:
        if self.pet.voice_pose in (None, "look", "think") and not self._busy_elsewhere():
            self.pet.voice_pose = pose

    def copy_last(self) -> bool:
        if not self.last_text:
            return False
        paste.set_text(self.last_text, private=False)
        return True

    def close(self) -> None:
        self.cancel()
        self.hook.stop()
        self.worker.alive = False


SIDE_HINT = {0xA4: "Alt+Tab, Alt+F4", 0xA5: "AltGr", 0xA2: "Ctrl+C, Ctrl+V", 0xA3: "Ctrl+C, Ctrl+V",
             0xA0: "заглавные буквы", 0xA1: "заглавные буквы", 0x5B: "Win+E, Win+D", 0x5C: "Win+E, Win+D"}
BOOL_PREFS = ("dictation", "dictation_clean", "dictation_commands", "dictation_symbols", "dictation_rescue",
              "dictation_hold_through", "dictation_chat_enter", "dictation_chat_noperiod", "dictation_chat_lower")


class DictationSettings(CardWindow):
    """Три вкладки: клавиша, текст, чаты. Галочки применяются сразу, поля — при уходе из поля и «Готово».
    Всё помнится в sherpa-settings.json."""

    WIDTH = 420
    WRAP = WIDTH - 44

    def __init__(self, pet, dictation: Dictation):
        super().__init__(pet.root, pet, self.WIDTH, 300, "Диктовка", "", pose="look")
        self.d = dictation
        p = pet.prefs
        self.vars = {k: tk.BooleanVar(self, value=bool(p.get(k))) for k in BOOL_PREFS}
        self.var_mode = tk.StringVar(self, value=p.get("dictation_mode", "hold"))
        self.key = str(dictation.spec)
        self.capture_job = None

        tabs = tk.Frame(self.body, bg=C["card"])
        tabs.pack(fill="x", pady=(10, 0))
        tk.Frame(self.body, bg=C["border"], height=1).pack(fill="x")
        self.holder = tk.Frame(self.body, bg=C["card"])
        self.holder.pack(fill="x")
        self.pages, self.tab_lbls = {}, {}
        for name in ("Клавиша", "Текст", "Чаты"):
            lbl = tk.Label(tabs, text=name, bg=C["card"], fg=C["muted"], font=(UI_SB, 10), padx=10, pady=4,
                           cursor="hand2")
            lbl.pack(side="left")
            lbl.bind("<Button-1>", lambda e, n=name: self.show_tab(n))
            self.tab_lbls[name] = lbl
            self.pages[name] = tk.Frame(self.holder, bg=C["card"])
        self._key_page(self.pages["Клавиша"])
        self._text_page(self.pages["Текст"])
        self._chat_page(self.pages["Чаты"])

        btns = tk.Frame(self.body, bg=C["card"])
        btns.pack(fill="x", pady=(14, 0))
        PillButton(btns, "Готово", self.close, w=100).pack(side="right")
        self.show_tab("Клавиша")
        self.focus_force()

    # --- кирпичики ---
    def _label(self, parent, text):
        tk.Label(parent, text=text.upper(), bg=C["card"], fg=C["muted"], font=(UI_SB, 8),
                 anchor="w").pack(fill="x", pady=(12, 2))

    def _hint(self, parent, text, pad=(0, 0)):
        lbl = tk.Label(parent, text=text, bg=C["card"], fg=C["soft"], font=(UI, 8), anchor="w", justify="left",
                       width=1, wraplength=self.WRAP)
        lbl.pack(fill="x", padx=(22, 0), pady=pad)
        return lbl

    def _check(self, parent, key, text, hint=None):
        tk.Checkbutton(parent, text=text, variable=self.vars[key], command=self._apply, bg=C["card"], fg=C["ink"],
                       activebackground=C["card"], selectcolor=C["white"], font=(UI, 10), anchor="w", bd=0,
                       highlightthickness=0).pack(fill="x", pady=(8, 0))
        if hint:
            self._hint(parent, hint)

    def _field(self, parent, value, lines=1):
        if lines == 1:
            w = tk.Entry(parent, font=(UI, 10), bg=C["white"], fg=C["ink"], relief="flat", bd=0,
                         highlightthickness=0, insertbackground=C["blue_dk"])
            w.insert(0, value)
            h = 34
        else:
            w = tk.Text(parent, height=lines, wrap="none", font=("Consolas", 9), bg=C["white"], fg=C["ink"],
                        relief="flat", bd=0, highlightthickness=0, insertbackground=C["blue_dk"], undo=True)
            w.insert("1.0", value)
            h = lines * 16 + 16
        box = Panel(parent, C["white"], C["card"], r=10, outline=C["border"], inner=w, pad=8, height=h)
        w.lift(box)
        box.pack(fill="x", pady=(4, 0))
        w.bind("<Button-1>", lambda e: self.focus_force(), add="+")
        w.bind("<FocusOut>", lambda e: self._apply(), add="+")
        clipboard_keys(w)
        return w

    def show_tab(self, name: str) -> None:
        for n, page in self.pages.items():
            page.pack_forget()
            self.tab_lbls[n].config(fg=C["blue_dk"] if n == name else C["muted"],
                                    bg=C["hover"] if n == name else C["card"])
        self.pages[name].pack(fill="x")
        self.fit()

    # --- вкладки ---
    def _key_page(self, f):
        self._check(f, "dictation", "Диктовка включена")
        self._label(f, "Клавиша")
        row = tk.Frame(f, bg=C["card"])
        row.pack(fill="x")
        self.key_lbl = tk.Label(row, text="", bg=C["chat"], fg=C["ink"], font=(UI_SB, 10), padx=10, pady=5)
        self.key_lbl.pack(side="left")
        LinkButton(row, "Назначить другую…", self.start_capture).pack(side="left", padx=(8, 0))
        LinkButton(row, "По умолчанию", lambda: self._set_key(keyhook.DEFAULT)).pack(side="right")
        self.key_note = tk.Label(f, text="", bg=C["card"], fg=C["soft"], font=(UI, 8), anchor="w",
                                 justify="left", width=1, wraplength=self.WRAP + 22)
        self.key_note.pack(fill="x", pady=(4, 0))
        self._label(f, "Как записывать")
        for k, v in MODES.items():
            tk.Radiobutton(f, text=v, value=k, variable=self.var_mode, command=self._apply, bg=C["card"],
                           fg=C["ink"], activebackground=C["card"], selectcolor=C["white"], font=(UI, 10),
                           anchor="w", bd=0, highlightthickness=0).pack(fill="x")
        self._label(f, "Надёжность")
        self._check(f, "dictation_rescue", "Не терять длинные записи",
                    "Запись дольше 10 с случайное сочетание (Alt+Tab) не выбрасывает — текст ляжет в буфер. "
                    "В режиме «нажать — нажать» Esc для отмены нужно нажать дважды.")
        self._check(f, "dictation_hold_through", "Держать сквозь клавиши",
                    "Держишь клавишу диктовки дольше секунды — можно нажимать другие (стрелки, Ctrl+V), "
                    "запись не прервётся. Alt+Tab тогда тоже не прервёт, и текст встанет в новое окно.")
        self._show_key()

    def _text_page(self, f):
        self._check(f, "dictation_clean", "Убирать слова-паразиты",
                    "«э», «эм», «ну», «типа», «короче», «как бы», «вот» — где выделены запятыми или в начале "
                    "фразы; повторы «я я». «Как бы ты поступил» и «вот файл» не трогаются.")
        self._check(f, "dictation_commands", "Команды голосом",
                    "«новая строка», «новый абзац», «открыть кавычки … закрыть кавычки», "
                    "«открыть скобку … закрыть скобку».")
        self._check(f, "dictation_symbols", "Знаки голосом",
                    "«запятая», «двоеточие», «вопросительный знак», «решётка», «нижнее подчёркивание», «слэш», "
                    "«тире», «смайлик»; почта: «иван собака mail точка ру» → ivan@mail.ru.")
        self._label(f, "Словарь замен")
        self.words = self._field(f, self.pet.prefs.get("dictation_words", ""), lines=5)
        self._hint(f, "По строке: что услышано = как писать. Например: шерпа = Шерпа, гига ам = GigaAM. "
                      "Целые слова, большие и маленькие буквы не важны.", pad=(4, 0))

    def _chat_page(self, f):
        self._label(f, "Программы-чаты")
        self.apps = self._field(f, self.pet.prefs.get("dictation_chat_apps", "telegram"))
        self._hint(f, "Через запятую: часть имени программы или заголовка окна. «telegram» — и приложение, "
                      "и Telegram в браузере. Только здесь работают галочки ниже.", pad=(4, 0))
        self._check(f, "dictation_chat_noperiod", "Без точки в конце", "«Привет, как дела.» → «Привет, как дела». "
                                                                      "Вопрос и восклицание остаются.")
        self._check(f, "dictation_chat_lower", "С маленькой буквы", "Как в живой переписке. «GigaAM», «США» не трогаются.")
        self._check(f, "dictation_chat_enter", "Отправлять сразу (Enter)",
                    "Через 0,7 с после вставки — Enter. Передумал — нажми Esc или любую клавишу.")

    # --- данные ---
    def _show_key(self, note: str | None = None, error: bool = False) -> None:
        spec = keyhook.safe_parse(self.key)
        self.key_lbl.config(text=spec.human())
        if note is None:
            if not self.d.ok:
                note, error = "Клавиатуру не слышу: хук Windows не поставился. Перезапусти Шерпу.", True
            elif spec.solo:
                note = (f"Зажми {spec.human()} и говори, отпусти — текст встанет под курсор. "
                        f"Короткое касание и сочетания ({SIDE_HINT.get(spec.vk, 'с другими клавишами')}) "
                        "работают как обычно.")
            else:
                note = f"Зажми {spec.human()} и говори, отпусти — текст встанет под курсор."
            if self.var_mode.get() == "toggle":
                note = note.replace("Зажми", "Нажми").replace(", отпусти —", ", нажми ещё раз —") + \
                    " Esc — отменить."
        self.key_note.config(text=note, fg=C["red"] if error else C["soft"])
        on = self.vars["dictation"].get() and self.d.ok
        self.set_subtitle("Включена" if on else "Выключена", ok=on)
        self.fit()

    def _apply(self) -> None:
        p = self.pet.prefs
        p.update({k: v.get() for k, v in self.vars.items()})
        p.update({"dictation_key": self.key, "dictation_mode": self.var_mode.get(),
                  "dictation_words": self.words.get("1.0", "end").strip()[:20000],
                  "dictation_chat_apps": self.apps.get().strip()[:500]})
        self.pet.save_prefs()
        self.d.apply_prefs()
        self._show_key()

    def _set_key(self, key: str) -> None:
        self.key = key
        self._apply()

    # --- назначить клавишу: следующее нажатие перехватывает хук ---
    def start_capture(self) -> None:
        if not self.d.ok:
            return
        self.d.cancel()
        self.key_lbl.config(text="нажми…", bg=C["sel"])
        self.key_note.config(text="Нажми клавишу или сочетание: один модификатор (например, правый Ctrl), "
                                  "F-клавишу или Ctrl/Alt/Win + клавишу. Esc — отмена.", fg=C["blue_dk"])
        self.fit()
        self.d.trigger.capture(lambda res: self.d.worker.post(self._captured, res))
        self.capture_job = self.after(10000, lambda: self._captured(None))

    def _captured(self, res) -> None:
        if self.capture_job is not None:
            self.after_cancel(self.capture_job)
            self.capture_job = None
        self.d.trigger.end_capture()
        if not self.winfo_exists():
            return
        self.key_lbl.config(bg=C["chat"])
        if isinstance(res, keyhook.KeySpec):
            self._set_key(str(res))
        elif isinstance(res, str):
            self._show_key(f"Не подходит: {res}.", error=True)
        else:
            self._show_key()

    def close(self) -> None:
        if self.capture_job is not None:
            self._captured(None)
        self._apply()
        self.pet.dictation_window = None
        self.destroy()
