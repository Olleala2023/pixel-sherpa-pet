# -*- coding: utf-8 -*-
"""
Десктоп-маскот Чиби-пёс Sherpa для Windows (живёт над панелью задач).
- Защищён от дубликатов через именованный мьютекс Windows.
- Гуляет вдоль панели задач (лицом по направлению движения), виляет хвостом и моргает.
- Засыпает (пускает z-z), если не трогать мышь и клавиатуру 90 секунд.
- При клике левой кнопкой мыши радостно прыгает («Ура!») или машет лапой.
- Перетаскивается мышью по экранным координатам (x_root, y_root) без дёрганья.
- Слушает файл sherpa-state.txt для интеграции со скриптами или Claude Code.
- Правый клик мыши открывает меню (выбор режима, размер 2x..5x, пауза ходьбы, выход).
"""
import ctypes
from ctypes import wintypes
import logging
import math
from pathlib import Path
import random
import sys
import time
import tkinter as tk

try:
    import winsound
except ImportError:  # не Windows — просто без звука
    winsound = None

from PIL import Image, ImageTk

from . import prefs
from .smooth import upscale
from .sprites import H, W, draw_chibi_frame

log = logging.getLogger("sherpa.pet")
TRANSPARENT_HEX = "#010203"
ROOT = Path(__file__).resolve().parent.parent  # корень проекта
STATE_FILE = ROOT / "sherpa-state.txt"
MUTEX_NAME = "Local\\SherpaChibiDesktopPetSingletonMutex"
_MUTEX = None  # дескриптор мьютекса одной копии; relaunch() отпускает его перед запуском новой
ERROR_ALREADY_EXISTS = 183

# Звуки падения (собирает tools/make_sounds.py)
SOUNDS_DIR = ROOT / "assets" / "sounds"
SND_LAND = SOUNDS_DIR / "sherpa_land.wav"
SND_BOUNCE = SOUNDS_DIR / "sherpa_bounce.wav"
SND_REMINDER = SOUNDS_DIR / "sherpa_reminder.wav"  # мелодия сработавшего напоминания (сгенерирована нейросетью, обрезана)

# Падение: настоящее ускорение в px/с², скорость растёт до самого удара
GRAVITY = 3000.0
MAX_FALL_SPEED = 3000.0      # px/с, упирается только при очень высоких бросках
RESTITUTION = [0.2, 0.12]    # доля скорости при 1-м и 2-м отскоке
MAX_BOUNCE_PX = 14.0         # отскок не выше, с какой высоты ни урони
MIN_BOUNCE_SPEED = 120.0     # px/с: медленнее — не отскакивает и молчит
TICK_MS = 30
FALL_TICK_MS = 16            # во время падения кадры чаще, чтобы было плавно
CLICK_DELAY_MS = 250         # одиночный клик ждёт: вдруг это первая половина двойного


def play_sound(path: Path):
    """Играет WAV асинхронно; новый звук обрывает предыдущий. Без файла — молча."""
    if winsound is None or not path.exists():
        return
    try:
        winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    except RuntimeError:
        pass


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("dwTime", wintypes.DWORD),
    ]


# Задаём корректные беззнаковые типы WinAPI, чтобы избежать переполнения знакового c_int
try:
    ctypes.windll.kernel32.GetTickCount.restype = wintypes.DWORD
    ctypes.windll.user32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]
    ctypes.windll.user32.GetLastInputInfo.restype = wintypes.BOOL
except Exception:
    pass


def acquire_single_instance_mutex():
    """Создаёт именованный мьютекс Windows. Возвращает дескриптор или None, если копия уже запущена."""
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.GetLastError.restype = wintypes.DWORD
        handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if handle and kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return None
        return handle
    except Exception:
        return True


def get_idle_seconds() -> float:
    """Возвращает, сколько секунд пользователь не трогал мышь и клавиатуру в Windows."""
    try:
        lii = LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
        if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
            now_tick = int(ctypes.windll.kernel32.GetTickCount()) & 0xFFFFFFFF
            last_tick = int(lii.dwTime) & 0xFFFFFFFF
            millis = (now_tick - last_tick) & 0xFFFFFFFF
            return max(0.0, millis / 1000.0)
    except Exception:
        pass
    return 0.0


def get_work_area():
    """Возвращает рабочую область экрана без панели задач Windows: (left, top, right, bottom)."""
    try:
        rect = wintypes.RECT()
        SPI_GETWORKAREA = 0x0030
        ctypes.windll.user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0)
        if rect.right > rect.left and rect.bottom > rect.top:
            return rect.left, rect.top, rect.right, rect.bottom
    except Exception:
        pass
    return 0, 0, 1920, 1040


def pil_to_tk_photo(pil_img, master) -> "ImageTk.PhotoImage":
    """RGBA → картинка Tk: полупрозрачное и прозрачное становится цветом-ключом окна (там видно рабочий стол)."""
    rgb = Image.new("RGB", pil_img.size, TRANSPARENT_HEX)
    rgb.paste(pil_img.convert("RGB"), mask=pil_img.getchannel("A").point(lambda a: 255 if a >= 128 else 0))
    return ImageTk.PhotoImage(rgb, master=master)


class SherpaDesktopPet:
    def __init__(self, scale: int | None = None):
        """scale=None — размер из запомненных настроек (sherpa-settings.json), по умолчанию 3."""
        self.prefs = prefs.load()
        if scale is None:
            scale = self.prefs["scale"]
        self.root = tk.Tk()
        self.root.title("Sherpa Pet")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=TRANSPARENT_HEX)
        self.root.wm_attributes("-transparentcolor", TRANSPARENT_HEX)

        self.scale = scale
        self.states = ["idle", "walk", "wave", "think", "jump", "sleep", "look", "drag"]
        self.sprites = {}
        self._build_sprites()

        self.canvas = tk.Canvas(
            self.root,
            width=W * self.scale,
            height=H * self.scale,
            bg=TRANSPARENT_HEX,
            highlightthickness=0,
            bd=0,
        )
        self.canvas.pack()
        self.img_id = self.canvas.create_image(0, 0, anchor="nw")

        left, top, right, bottom = get_work_area()
        self.work_left = left
        self.work_top = top
        self.work_right = right
        self.ground_y = bottom - (H * self.scale) + (2 * self.scale)

        self.x = float(right - (W * self.scale) - 140)
        self.y = float(self.ground_y)
        self.vx = -2.0
        self.vy = 0.0          # px/с, плюс — вниз
        self.falling = False
        self.bounces = 0
        self.sound_on = self.prefs["sound"]
        self.last_tick = time.monotonic()
        # В базовом спрайте (flip_x=False) хвост слева, нос смотрит вправо.
        # Поэтому при движении влево (vx < 0) включаем отражение facing_left = True.
        self.facing_left = True

        self.state = "idle"
        self.roaming = self.prefs["roaming"]
        self.frame = 0
        self.last_frame_time = time.monotonic()
        self.eyes_closed = False
        self.blink_until = 0.0
        self.extra_blinks = 0
        self.next_blink = time.monotonic() + random.uniform(1.4, 4.2)
        self.tail_pose = False
        self.flicks_left = 0
        self.tail_next = time.monotonic() + random.uniform(0.4, 1.6)
        self.state_until = time.monotonic() + 4.0
        self.temp_override_until = 0.0

        self.dragging = False
        self.drag_moved = False
        self.press_root_x = 0
        self.press_root_y = 0
        self.start_win_x = 0.0
        self.start_win_y = 0.0
        self.click_job = None

        # Голосовая справка (voice.py): поза на время записи/ответа и открытые окна
        self.voice_pose = None
        self.voice_window = None
        self.history_window = None
        self.settings_window = None
        self.brain_client = None
        self.bubble = None  # облачко над псом (bubble.py): вопрос и ответ без окна
        self.reminders: list[dict] = []  # {"at": time.time(), "text", "job"} — ставит нейронка (brain/tools.py)
        self.restarting = False
        self.updating = False
        self.installing = False  # идёт проверка установки или доставка недостающего (selfcheck.py)
        self.speaker = None  # озвучка ответов (speech.py), создаётся при первой надобности
        self.speech_warned = False  # про поломку озвучки говорим один раз за запуск
        try:
            from .hotkey import GlobalHotkey

            self.hotkey = GlobalHotkey()  # Ctrl+Alt+Space — спросить, не трогая мышь
        except Exception as e:  # noqa: BLE001 — не Windows или клавиша занята: живём без неё
            log.warning("горячая клавиша Ctrl+Alt+Space не взята: %s", e)
            self.hotkey = None
        # диктовка (dictation.py): зажал левый Alt — говоришь — отпустил, текст встаёт под курсор
        self.dictation = None
        self.dictation_window = None
        try:
            from .dictation import Dictation

            self.dictation = Dictation(self, self._client())
        except Exception as e:  # noqa: BLE001 — нет numpy/sounddevice или не Windows: без диктовки
            log.error("диктовка не загрузилась", exc_info=(type(e), e, e.__traceback__))
            self.dictation = None
            from .voice import err_text

            self.root.after(3000, lambda t=err_text(e): self._say(
                "Диктовка не загрузилась", f"{t} · меню → «Отчёт для поддержки…»", 30.0))
        self.root.report_callback_exception = self._tk_error

        self.canvas.bind("<ButtonPress-1>", self.on_press)
        self.canvas.bind("<B1-Motion>", self.on_drag)
        self.canvas.bind("<ButtonRelease-1>", self.on_release)
        self.canvas.bind("<Double-Button-1>", self.on_double_click)
        self.canvas.bind("<Button-3>", self.on_right_click)

        self._build_menu()
        self._clamp_position()
        self._update_geometry()
        self._draw()

    def _build_sprites(self):
        """Кадры строятся по мере надобности (_sprite): сглаживание при 4×–5× стоит ~20 мс на кадр."""
        self.sprites.clear()
        self._big = {}  # (поза, кадр, моргает, хвост) → увеличенная картинка PIL без отражения

    def _sprite(self, key):
        photo = self.sprites.get(key)
        if photo is None:
            st, flip, frame, blink, wag = key
            base = (st, frame, blink, wag)
            big = self._big.get(base)
            if big is None:
                big = self._big[base] = upscale(draw_chibi_frame(st, frame, blink=blink, wag=wag), self.scale)
            img = big.transpose(Image.FLIP_LEFT_RIGHT) if flip else big
            photo = self.sprites[key] = pil_to_tk_photo(img, self.root)
        return photo

    def _build_menu(self):
        self.menu = tk.Menu(self.root, tearoff=0)
        hk = f", {self.hotkey.combo}" if self.hotkey and self.hotkey.ok else ""
        self.menu.add_command(label=f"Спросить голосом… (двойной клик{hk})", command=self.ask_voice)
        self.menu.add_command(label="Спросить про скопированный текст…", command=self.ask_clipboard)
        if self.dictation is not None:
            self.menu.add_command(label="Диктовка…", command=self.open_dictation)
            self.menu.add_command(label="Скопировать последнюю диктовку", command=self.copy_dictation)
        self.menu.add_command(label="История запросов…", command=self.open_history)
        self.menu.add_command(label="Настройки нейронки…", command=self.open_settings)
        self.reminders_menu = tk.Menu(self.menu, tearoff=0, postcommand=self._fill_reminders_menu)
        self.menu.add_cascade(label="Напоминания", menu=self.reminders_menu)
        self.menu.add_command(label="Перезапустить мозг", command=self.restart_brain)
        self.menu.add_command(label="Проверить обновления", command=self.check_updates)
        self.menu.add_command(label="Проверить установку", command=self.check_install)
        self.menu.add_command(label="Отчёт для поддержки…", command=self.make_report)
        self.menu.add_separator()
        # галочки показывают, что включено сейчас
        self.var_roam = tk.BooleanVar(self.root, value=self.roaming)
        self.var_sound = tk.BooleanVar(self.root, value=self.sound_on)
        self.var_scale = tk.IntVar(self.root, value=self.scale)
        self.var_bubble = tk.BooleanVar(self.root, value=self.prefs["bubble"])
        self.menu.add_checkbutton(label="Гулять по панели", variable=self.var_roam, command=self.toggle_roaming)
        self.menu.add_checkbutton(label="Звуки", variable=self.var_sound, command=self.toggle_sound)
        self.menu.add_checkbutton(label="Отвечать облачком (без окна)", variable=self.var_bubble,
                                  command=self.save_prefs)
        self.var_speak = tk.BooleanVar(self.root, value=self.prefs["speak"])
        self.var_voice = tk.StringVar(self.root, value=self.prefs["speak_voice"])
        self.menu.add_checkbutton(label="Озвучивать ответы на голосовые", variable=self.var_speak,
                                  command=self.toggle_speak)
        voice_menu = tk.Menu(self.menu, tearoff=0)
        for v, label in (("xenia", "Ксения (xenia)"), ("eugene", "Евгений (eugene)")):
            voice_menu.add_radiobutton(label=label, variable=self.var_voice, value=v,
                                       command=lambda v=v: self.change_voice(v))
        self.menu.add_cascade(label="Голос озвучки", menu=voice_menu)
        size_menu = tk.Menu(self.menu, tearoff=0)
        for s, label in ((2, "Мелкий (2x)"), (3, "Средний (3x)"), (4, "Крупный (4x, сглаженный)"),
                         (5, "Очень крупный (5x, сглаженный)")):
            size_menu.add_radiobutton(label=label, variable=self.var_scale, value=s,
                                      command=lambda sc=s: self.change_scale(sc))
        self.menu.add_cascade(label="Размер", menu=size_menu)
        self.menu.add_separator()
        self.menu.add_command(label="Закрыть Шерпу", command=self.quit)

    def _tk_error(self, exc, val, tb):
        """Ошибка в обработчике Tk: раньше под pythonw пропадала, теперь — в журнал."""
        log.error("ошибка в обработчике Tk", exc_info=(exc, val, tb))

    def make_report(self):
        """Меню → «Отчёт для поддержки…»: zip с журналами на рабочем столе, показываем его в проводнике."""
        from . import log as slog
        from .voice import _Worker, err_text

        self._say("Собираю отчёт…", "", 30.0)
        w = _Worker(self.root)
        status = self.dictation.status() if self.dictation is not None else "не загружена"
        prefs_now = dict(self.prefs)

        def done(path):
            w.alive = False
            try:
                import subprocess

                subprocess.Popen(["explorer", f"/select,{path}"])
            except OSError:
                pass
            self._say("Отчёт готов ✓", f"{path.name} — пришлите этот файл разработчику", 30.0)

        def fail(e):
            w.alive = False
            log.error("отчёт не собрался", exc_info=(type(e), e, e.__traceback__))
            self._say(f"Отчёт не собрался: {err_text(e)}", f"журнал: {slog.LOG_PATH}", 30.0)

        w.run(lambda: slog.build_report(prefs_now, status), done, fail)

    def quit(self):
        log.info("закрытие по меню")
        self.stop_speech()
        self.root.destroy()

    # --- озвучка ответов на голосовые вопросы (мозг: /speak, Silero) ---
    def _speaker(self):
        if self.speaker is None:
            from .speech import Speaker
            from .voice import _Worker

            self.speaker = Speaker(self._client(), _Worker(self.root), on_error=self._speech_failed,
                                   after=self.root.after, after_cancel=self.root.after_cancel)
        return self.speaker

    # Ответ на голосовой вопрос читается потоком: speech_begin при отправке вопроса, speech_feed на каждый кусок
    # ответа нейронки, speech_end в конце. Пёс начинает говорить с первого законченного предложения.
    def speech_warm(self):
        """Человек начал записывать вопрос: мозг тем временем загружает модель озвучки."""
        if self.var_speak.get():
            self._speaker().warm()

    def speech_begin(self):
        if self.var_speak.get():
            self._speaker().begin(self.var_voice.get())

    def speech_feed(self, text: str):
        if self.var_speak.get() and self.speaker is not None:
            self.speaker.feed(text)

    def speech_end(self, full_text: str = ""):
        if self.var_speak.get() and self.speaker is not None:
            self.speaker.end(full_text)

    def stop_speech(self):
        """Оборвать речь: начался новый вопрос или запись (микрофон услышал бы пса)."""
        if self.speaker is not None:
            self.speaker.stop()

    def toggle_speak(self):
        if not self.var_speak.get():
            self.stop_speech()
        self.save_prefs()

    def change_voice(self, voice: str):
        """Выбор голоса в меню: сохраняем и сразу даём послушать."""
        self.var_voice.set(voice)
        self.save_prefs()
        self._speaker().speak("Привет! Я Шерпа. Так звучит этот голос.", voice)

    def _speech_failed(self, e):
        if self.speech_warned:
            return
        from .voice import err_text

        self.speech_warned = True
        self._say(f"🔇 Озвучка не работает: {err_text(e)}", "выключить — в меню", 12.0)

    def toggle_roaming(self):
        self.roaming = self.var_roam.get()
        if not self.roaming and self.state == "walk":
            self.state = "idle"
            self._draw()
        self.save_prefs()

    def toggle_sound(self):
        self.sound_on = self.var_sound.get()
        self.save_prefs()

    def save_prefs(self):
        """Размер, галочки и диктовка — в sherpa-settings.json: при следующем запуске пёс такой же."""
        self.prefs.update({"scale": self.scale, "roaming": self.roaming, "sound": self.sound_on,
                           "bubble": self.var_bubble.get(), "speak": self.var_speak.get(),
                           "speak_voice": self.var_voice.get()})
        prefs.save(self.prefs)

    def _clamp_position(self):
        min_x = float(self.work_left + 8)
        max_x = float(max(min_x, self.work_right - (W * self.scale) - 8))
        min_y = float(self.work_top + 8)
        max_y = float(self.ground_y)
        self.x = max(min_x, min(max_x, self.x))
        self.y = max(min_y, min(max_y, self.y))

    def change_scale(self, new_scale: int):
        self.scale = new_scale
        self.var_scale.set(new_scale)
        self.save_prefs()
        self._build_sprites()
        self.canvas.config(width=W * self.scale, height=H * self.scale)
        left, top, right, bottom = get_work_area()
        self.work_left = left
        self.work_top = top
        self.work_right = right
        self.ground_y = bottom - (H * self.scale) + (2 * self.scale)
        self.y = float(self.ground_y)
        self.falling = False
        self.vy = 0.0
        self._clamp_position()
        self._update_geometry()
        self._draw()

    def on_press(self, event):
        self.dragging = True
        self.falling = False  # поймали на лету
        self.drag_moved = False
        self.press_root_x = event.x_root
        self.press_root_y = event.y_root
        self.start_win_x = self.x
        self.start_win_y = self.y

    def on_drag(self, event):
        if not self.dragging:
            return
        dx = event.x_root - self.press_root_x
        dy = event.y_root - self.press_root_y
        if not self.drag_moved and (abs(dx) > 4 or abs(dy) > 4):
            self.drag_moved = True
        if not self.drag_moved:
            return
        self.x = self.start_win_x + dx
        self.y = self.start_win_y + dy
        self._clamp_position()
        self.state = "drag"
        self._update_geometry()

    def on_release(self, event):
        if not self.dragging:
            return
        self.dragging = False
        now = time.monotonic()
        if not self.drag_moved:
            # Короткий клик — реакция с задержкой: если придёт второй клик, это двойной (окно справки)
            if self.click_job is not None:
                self.root.after_cancel(self.click_job)
            self.click_job = self.root.after(CLICK_DELAY_MS, self._click_reaction)
        else:
            if self.y >= self.ground_y:
                self.y = float(self.ground_y)
                self.state = "idle"
                self.state_until = now + 3.0
                self._draw()
            else:
                # отпустили в воздухе — падает с нуля, отскоки считаются заново
                self.vy = 0.0
                self.bounces = 0
                self.falling = True

    def _click_reaction(self):
        """Одиночный клик — радуется или машет лапой (даже если выбрана ручная поза)."""
        self.click_job = None
        if self.bubble is not None and self.bubble.recording:  # щелчок во время записи — «готово»
            self.bubble.stop_record()
            return
        self.hold_pose(random.choice(["jump", "wave", "look"]), 3.0)

    def hold_pose(self, st, seconds):
        now = time.monotonic()
        self.state = st
        self.state_until = now + seconds
        self.temp_override_until = now + seconds
        self._draw()

    def on_double_click(self, event):
        # Второе нажатие двойного клика приходит сюда вместо on_press: отменяем отложенный одиночный
        if self.click_job is not None:
            self.root.after_cancel(self.click_job)
            self.click_job = None
        self.dragging = False
        if self.var_bubble.get():
            self.ask_bubble()
        else:
            self.open_voice()

    def ask_voice(self):
        """Горячая клавиша и пункт меню: облачком — запись/готово; окном — открыть и начать/закончить запись."""
        if self.var_bubble.get():
            self.ask_bubble()
            return
        self.open_voice()
        if self.voice_window is not None:
            self.voice_window.toggle_record()

    # --- напоминания (их ставит нейронка инструментом set_reminder) ---
    def handle_actions(self, actions):
        for a in actions or ():
            if a.get("type") == "reminder" and a.get("in_s"):
                self.add_reminder(float(a["in_s"]), a.get("text") or "Напоминание")

    def add_reminder(self, in_s: float, text: str):
        r = {"at": time.time() + in_s, "text": text}
        r["job"] = self.root.after(int(in_s * 1000), lambda: self._fire_reminder(r))
        self.reminders.append(r)

    def _fire_reminder(self, r):
        if r not in self.reminders:
            return
        if not self._say(f"⏰ {r['text']}", "щёлкни ×, чтобы закрыть", 120.0):
            r["job"] = self.root.after(5000, lambda: self._fire_reminder(r))  # облачко занято разговором
            return
        self.reminders.remove(r)
        self.hold_pose("jump", 2.0)
        if self.sound_on:
            play_sound(SND_REMINDER)

    def cancel_reminder(self, r):
        if r in self.reminders:
            self.root.after_cancel(r["job"])
            self.reminders.remove(r)

    def _fill_reminders_menu(self):
        m = self.reminders_menu
        m.delete(0, "end")
        if not self.reminders:
            m.add_command(label="Нет напоминаний. Скажите: «напомни через 10 минут…»", state="disabled")
            return
        for r in sorted(self.reminders, key=lambda x: x["at"]):
            when = time.strftime("%H:%M", time.localtime(r["at"]))
            text = r["text"] if len(r["text"]) <= 40 else r["text"][:39] + "…"
            m.add_command(label=f"{when} — {text}  (отменить)", command=lambda r=r: self.cancel_reminder(r))

    def _get_bubble(self):
        if self.bubble is None or not self.bubble.winfo_exists():
            from .bubble import Bubble

            self.bubble = Bubble(self, self._client())
        return self.bubble

    def _say(self, text, hint="", seconds=8.0, action=None) -> bool:
        return self._get_bubble().say(text, hint, seconds, action=action)

    # --- перезапуск мозга: свежий config.toml и код без диспетчера задач ---
    def restart_brain(self):
        if self.restarting:
            return
        from .voice import _Worker, err_text

        self.restarting = True
        self._say("Перезапускаю мозг…", "", 30.0)
        self.hold_pose("think", 30.0)
        w = _Worker(self.root)

        def done(_):
            w.alive = False
            self.restarting = False
            self.hold_pose("wave", 2.0)
            self._say("Мозг перезапущен ✓", "новый конфиг подхвачен", 5.0)

        def fail(e):
            w.alive = False
            self.restarting = False
            self.temp_override_until = 0.0
            self._say(err_text(e), "", 10.0)

        w.run(self._client().restart, done, fail)

    # --- обновление с GitHub (updater.py): сам выбирает git или ZIP ---
    def check_updates(self, manual: bool = True):
        """manual=False — тихая автопроверка при запуске: облачко только если есть что ставить."""
        if self.updating:
            return
        from . import updater
        from .voice import _Worker

        self.updating = True
        if manual:
            self._say("Проверяю обновления…", "", 30.0)
        w = _Worker(self.root)

        def done(info):
            w.alive = False
            self.updating = False
            updater.mark_checked()
            if not info.available:
                if manual:
                    self._say("У вас последняя версия ✓", "", 5.0)
                return
            text = updater.describe(info)
            if info.blocked:
                if manual:
                    self._say(text, info.blocked, 30.0)
                return
            if not self._say(text, "пёс скачает её и перезапустится сам", 120.0,
                             action=("", "Обновить", lambda: self.apply_update(info))):
                pass  # облачко занято разговором — напомним при следующей проверке

        def fail(e):
            w.alive = False
            self.updating = False
            log.warning("не проверил обновления: %s", e)
            if manual:
                self._say(f"Не проверил обновления: {e}", "", 10.0)

        w.run(updater.check, done, fail)

    def apply_update(self, info):
        from . import updater
        from .voice import _Worker

        if self.updating:
            return
        self.updating = True
        self._say("Обновляюсь…", "это займёт до минуты, если нужны новые пакеты", 300.0)
        self.hold_pose("think", 300.0)
        w = _Worker(self.root)

        def work():
            updater.apply(info)
            try:  # мозг тоже на новом коде: гасим, пёс поднимет его при первом вопросе
                self._client().stop()
            except Exception:  # noqa: BLE001
                pass

        def done(_):
            w.alive = False
            self._say("Готово! Перезапускаюсь…", "", 10.0)
            self.root.after(1200, self.relaunch)

        def fail(e):
            w.alive = False
            self.updating = False
            self.temp_override_until = 0.0
            log.error("не обновился: %s", e, exc_info=(type(e), e, e.__traceback__))
            self._say(f"Не обновился: {e}", "", 30.0)

        w.run(work, done, fail)

    # --- проверка установки (selfcheck.py): всё ли на месте, и кнопка «Установить» на недостающее ---
    def check_install(self, manual: bool = True):
        """manual=False — тихая проверка при запуске: облачко только если есть недостающее и его ещё не предлагали."""
        if self.installing:
            return
        from . import selfcheck
        from .voice import _Worker

        self.installing = True
        if manual:
            self._say("Проверяю установку…", "", 30.0)
        w = _Worker(self.root)
        speak = bool(self.prefs.get("speak", True))

        def done(problems):
            w.alive = False
            self.installing = False
            if not problems:
                if manual:
                    self._say("Всё на месте ✓", "пакеты, распознавание речи и озвучка", 5.0)
                return
            if not manual and selfcheck.already_shown(problems):
                return  # это уже предлагали — не надоедаем при каждом запуске
            text, hint = selfcheck.describe(problems)
            if self._say(text, hint, 120.0, action=("", "Установить", lambda: self.fix_install(problems))):
                selfcheck.mark_shown(problems)
            # облачко занято разговором — не отмечаем, предложим при следующей проверке

        def fail(e):
            w.alive = False
            self.installing = False
            log.warning("не проверил установку: %s", e)
            if manual:
                self._say(f"Не проверил установку: {e}", "", 10.0)

        w.run(lambda: selfcheck.find_problems(speak=speak), done, fail)

    def fix_install(self, problems):
        if self.installing:
            return
        from . import selfcheck
        from .voice import _Worker

        self.installing = True
        self._say("Докладываю недостающее…", "это может занять несколько минут", 1800.0)
        self.hold_pose("think", 1800.0)
        w = _Worker(self.root)

        def work():
            restart = selfcheck.run_steps(problems, on_step=lambda p: w.post(self._say_installing, p))
            try:  # мозг видел старый набор пакетов и моделей: гасим, пёс поднимет его при первом вопросе
                self._client().stop()
            except Exception:  # noqa: BLE001
                pass
            return restart

        def done(restart):
            w.alive = False
            self.installing = False
            self.temp_override_until = 0.0
            log.info("установка недостающего: %s", ", ".join(p.key for p in problems))
            if restart:  # новые пакеты видны только свежему процессу
                self._say("Готово! Перезапускаюсь…", "", 10.0)
                self.root.after(1200, self.relaunch)
            else:
                self.hold_pose("wave", 2.0)
                self._say("Готово ✓", "новое подхвачено", 6.0)

        def fail(e):
            w.alive = False
            self.installing = False
            self.temp_override_until = 0.0
            log.error("не доставил недостающее: %s", e, exc_info=(type(e), e, e.__traceback__))
            self._say(f"Не получилось: {e}", "меню → «Проверить установку» — повторить", 30.0)

        w.run(work, done, fail)

    def _say_installing(self, p):
        self._say(f"Ставлю: {p.title}…", "не закрывайте пса, это несколько минут", 1800.0)

    def _auto_check_install(self):
        self.check_install(manual=False)

    def relaunch(self):
        """Запускает свежую копию пса и закрывает эту: мьютекс отпускаем заранее, иначе новая сразу выйдет."""
        import subprocess

        global _MUTEX
        if _MUTEX and _MUTEX is not True:
            try:
                ctypes.windll.kernel32.CloseHandle(_MUTEX)
            except Exception:  # noqa: BLE001
                pass
            _MUTEX = None
        exe = Path(sys.executable)
        pyw = exe.with_name("pythonw.exe")
        subprocess.Popen([str(pyw if pyw.exists() else exe), str(ROOT / "sherpa_pet.py")], cwd=str(ROOT),
                         creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
        if self.hotkey is not None:
            self.hotkey.stop()
        if self.dictation is not None:
            self.dictation.close()
        self.root.destroy()

    def _auto_check_updates(self):
        from . import updater

        if updater.due_for_auto_check():
            self.check_updates(manual=False)

    def ask_bubble(self):
        """Вопрос облачком: двойной щелчок — запись, ещё щелчок — готово."""
        self._get_bubble().toggle()

    def ask_clipboard(self):
        """Пункт меню: запись облачком, к вопросу сразу приложен текст из буфера (в окне справки — Ctrl+V в поле)."""
        b = self._get_bubble()
        if b.busy:
            return
        if b.recording:
            if not b.attach:
                b.toggle_attach()
        else:
            b.start_record(attach=True)

    def _bubble_shown(self) -> bool:
        return self.bubble is not None and self.bubble.shown

    def _client(self):
        from .voice import BrainClient

        if self.brain_client is None:
            self.brain_client = BrainClient()
        return self.brain_client

    def open_voice(self):
        if self.voice_window is not None and self.voice_window.winfo_exists():
            self.voice_window.deiconify()
            self.voice_window.lift()
            self.voice_window.focus_force()
            return
        from .voice_ui import VoiceWindow

        self.voice_window = VoiceWindow(self, self._client())

    def open_history(self):
        if self.history_window is not None and self.history_window.winfo_exists():
            self.history_window.lift()
            self.history_window.load()
            return
        from .voice_ui import HistoryWindow

        self.history_window = HistoryWindow(self, self._client())

    def open_settings(self):
        if self.settings_window is not None and self.settings_window.winfo_exists():
            self.settings_window.lift()
            return
        from .voice_ui import SettingsWindow

        self.settings_window = SettingsWindow(self, self._client())

    def open_dictation(self):
        if self.dictation_window is not None and self.dictation_window.winfo_exists():
            self.dictation_window.lift()
            return
        from .dictation import DictationSettings

        self.dictation_window = DictationSettings(self, self.dictation)

    def copy_dictation(self):
        if self.dictation.copy_last():
            self._say("Последняя диктовка в буфере", "вставь Ctrl+V", 4.0)
        else:
            self._say("Диктовок пока не было", f"зажми {self.dictation.spec.human()} и говори", 5.0)

    def on_right_click(self, event):
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    def _read_external_state(self):
        if not STATE_FILE.exists():
            return None
        try:
            txt = STATE_FILE.read_text(encoding="utf-8").strip().lower()
            if txt in self.states:
                return txt
        except Exception:
            pass
        return None

    def _update_geometry(self):
        self.root.geometry(f"{W * self.scale}x{H * self.scale}+{int(self.x)}+{int(self.y)}")
        if self._bubble_shown():
            self.bubble.follow()

    def _step_blink(self, now):
        if self.state in ("sleep", "jump"):
            return False
        if self.eyes_closed:
            if now < self.blink_until:
                return False
            self.eyes_closed = False
            if self.extra_blinks > 0:
                self.extra_blinks -= 1
                self.next_blink = now + random.uniform(0.09, 0.2)
            else:
                roll = random.random()
                if roll < 0.14:
                    gap = random.uniform(0.55, 1.35)
                elif roll < 0.84:
                    gap = random.uniform(2.1, 5.6)
                else:
                    gap = random.uniform(6.2, 10.5)
                self.next_blink = now + gap
            return True
        if now < self.next_blink:
            return False
        self.eyes_closed = True
        self.blink_until = now + random.uniform(0.08, 0.17)
        if self.extra_blinks == 0 and random.random() < 0.32:
            self.extra_blinks = 1 if random.random() < 0.82 else 2
        return True

    def _step_tail(self, now):
        if now < self.tail_next:
            return False
        if self.flicks_left > 0:
            self.tail_pose = not self.tail_pose
            self.flicks_left -= 1
            if self.flicks_left == 0:
                rest = random.uniform(2.4, 6.5) if self.state == "sleep" else random.uniform(0.55, 2.6)
                self.tail_next = now + rest
            else:
                self.tail_next = now + random.uniform(0.11, 0.4)
            return True
        if self.state == "sleep":
            if random.random() < 0.3:
                self.tail_pose = not self.tail_pose
                self.flicks_left = 1
                self.tail_next = now + random.uniform(0.16, 0.4)
            else:
                self.tail_next = now + random.uniform(2.2, 6.0)
            return self.flicks_left == 1
        roll = random.random()
        if roll < 0.22:
            self.tail_next = now + random.uniform(0.7, 2.1)
            return False
        if roll < 0.58:
            count = random.choice([2, 3, 3, 4, 5])
            hold = random.uniform(0.12, 0.32)
        else:
            count = random.choice([1, 1, 2])
            hold = random.uniform(0.4, 0.95)
        self.tail_pose = not self.tail_pose
        self.flicks_left = count - 1
        self.tail_next = now + hold
        return True

    def _step_fall(self, dt, now):
        """Шаг падения на dt секунд. Возвращает путь к звуку, если был удар о панель, иначе None."""
        # сначала скорость, потом позиция: ускорение видно с первого кадра
        self.vy = min(MAX_FALL_SPEED, self.vy + GRAVITY * dt)
        self.y += self.vy * dt
        if self.y < self.ground_y:
            return None
        self.y = float(self.ground_y)
        impact = self.vy
        if self.bounces == 0:
            snd = SND_LAND
            self.state = "jump"
            self.state_until = now + 1.2
            self.temp_override_until = now + 1.2
        else:
            snd = SND_BOUNCE if impact > MIN_BOUNCE_SPEED else None
        if self.bounces < len(RESTITUTION) and impact > MIN_BOUNCE_SPEED:
            v = min(impact * RESTITUTION[self.bounces], math.sqrt(2 * GRAVITY * MAX_BOUNCE_PX))
            self.vy = -v
            self.bounces += 1
        else:
            self.vy = 0.0
            self.falling = False
        return snd

    def _draw(self):
        flip =self.facing_left and self.state in ("walk", "idle")
        key = (self.state, flip, self.frame % 4, self.eyes_closed, self.tail_pose)
        self.canvas.itemconfig(self.img_id, image=self._sprite(key))

    def tick(self):
        now = time.monotonic()
        dt = min(0.05, now - self.last_tick)  # окно подвисло — не проваливаемся сквозь панель
        self.last_tick = now

        left, top, right, bottom = get_work_area()
        self.work_left = left
        self.work_top = top
        self.work_right = right
        self.ground_y = bottom - (H * self.scale) + (2 * self.scale)

        if not self.dragging:
            if self.falling or self.y < self.ground_y:
                if not self.falling:  # например, панель задач сдвинулась
                    self.falling, self.vy, self.bounces = True, 0.0, 0
                snd = self._step_fall(dt, now)
                if snd and self.sound_on:
                    play_sound(snd)
                self._clamp_position()
                self._update_geometry()
            else:
                self.y = float(self.ground_y)
                ext = self._read_external_state()
                idle_sec = get_idle_seconds()

                if self.voice_pose:  # слушает / думает над голосовым вопросом
                    self.state = self.voice_pose
                elif now < self.temp_override_until:
                    pass
                elif ext:
                    self.state = ext
                elif idle_sec >= 90.0:
                    self.state = "sleep"
                else:
                    if self.state == "sleep":
                        self.state = "wave"
                        self.state_until = now + 2.2
                    elif now >= self.state_until:
                        if self.roaming and not self._bubble_shown():
                            self.state = random.choices(
                                ["idle", "walk", "wave", "think"],
                                weights=[40, 38, 12, 10],
                                k=1,
                            )[0]
                        else:
                            self.state = random.choices(["idle", "wave", "think"], weights=[75, 15, 10], k=1)[0]
                        self.state_until = now + random.uniform(3.0, 6.5)
                        if self.state == "walk":
                            self.vx = random.choice([-1.8, 1.8])
                            # При движении влево (vx < 0) отражаем спрайт (facing_left = True)
                            self.facing_left = self.vx < 0

                if self.state == "walk" and self._bubble_shown():
                    self.state = "idle"
                if self.state == "walk" and self.roaming:
                    self.x += self.vx
                    min_x = self.work_left + 16
                    max_x = self.work_right - (W * self.scale) - 16
                    if self.x <= min_x:
                        self.x = float(min_x)
                        self.vx = abs(self.vx)
                        self.facing_left = False
                    elif self.x >= max_x:
                        self.x = float(max_x)
                        self.vx = -abs(self.vx)
                        self.facing_left = True
                    self._update_geometry()

        if self.hotkey is not None and self.hotkey.pressed():
            self.ask_voice()

        redraw = False
        if now - self.last_frame_time >= 0.22:
            self.frame = (self.frame + 1) % 4
            self.last_frame_time = now
            redraw = True
        if self._step_blink(now):
            redraw = True
        if self._step_tail(now):
            redraw = True
        if redraw:
            self._draw()

        self.root.after(FALL_TICK_MS if self.falling else TICK_MS, self.tick)

    def run(self):
        self.last_tick = time.monotonic()
        self.root.after(TICK_MS, self.tick)
        self.root.mainloop()


def main():
    import argparse

    parser = argparse.ArgumentParser(description="Sherpa Chibi Desktop Pet")
    parser.add_argument("--scale", type=int, default=None, choices=prefs.SCALES,
                        help="Размер 2..5 (4 и 5 — со сглаженными углами); без него — запомненный, по умолчанию 3")
    parser.add_argument("--screenshot-test", action="store_true", help="Exit after 0.8s for testing")
    args = parser.parse_args()

    from . import log as slog

    slog.setup()
    slog.startup(prefs.load())
    global _MUTEX
    _MUTEX = acquire_single_instance_mutex()
    if not _MUTEX and not args.screenshot_test:
        log.info("пёс уже запущен (мьютекс занят) — эта копия выходит")
        sys.exit(0)

    try:
        pet = SherpaDesktopPet(scale=args.scale)
    except Exception as e:  # noqa: BLE001 — без журнала под pythonw пёс просто «не появлялся»
        log.critical("пёс не запустился", exc_info=(type(e), e, e.__traceback__))
        raise
    log.info("пёс запущен, размер %dx", pet.scale)
    if args.screenshot_test:
        pet.root.after(800, pet.root.destroy)
    else:
        pet.root.after(25_000, pet._auto_check_install)  # после обновления пёс перезапускается — проверим, всё ли на месте
        pet.root.after(60_000, pet._auto_check_updates)  # через минуту после старта, не чаще раза в сутки
    pet.run()
    log.info("главный цикл завершён")


if __name__ == "__main__":
    main()
