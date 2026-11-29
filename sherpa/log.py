# -*- coding: utf-8 -*-
"""Журнал питомца и «отчёт для поддержки»: чтобы на чужом компьютере было видно, что и где сломалось.

Пёс живёт под pythonw — консоли нет, и раньше любая ошибка пропадала молча. Теперь:
- sherpa-pet.log в корне проекта (вращается: до 3 файлов по ~400 КБ) — запуск, окружение, хук клавиатуры,
  каждая диктовка (куда вставляли, чем кончилось), ошибки с трейсбэком; необработанные исключения тоже тут;
- отчёт (меню пса → «Отчёт для поддержки…») — один zip на рабочем столе: журнал пса, хвост журнала мозга,
  версии Windows/Python/пакетов, настройки, список микрофонов, живые программы-соперники за клавишу.

Что в журнал НЕ попадает: распознанный и продиктованный текст, заголовки окон, нажатые клавиши, ключ API.
Пишем только имя программы (telegram, notepad), класс окна, длину текста, длительность и коды ошибок.
"""
from __future__ import annotations

import ctypes
import json
import logging
import logging.handlers
import os
import platform
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_PATH = ROOT / "sherpa-pet.log"
BRAIN_LOG = ROOT / "brain" / "data" / "brain.log"
SETTINGS_PATH = ROOT / "sherpa-settings.json"
VERSION_PATH = ROOT / ".sherpa-version"
LOG_BYTES, LOG_BACKUPS = 400_000, 2
BRAIN_TAIL_LINES = 500
WATCH_PROCS = ("python", "pythonw", "hex", "autohotkey", "ahk", "sherpa")  # кто может мешать или быть пёсом
PACKAGES = ("numpy", "sounddevice", "pywin32", "Pillow", "sherpa-onnx", "fastapi", "uvicorn", "pydantic-ai",
            "keyring", "torch", "num2words")

log = logging.getLogger("sherpa")
_ready = False
FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def setup(path: Path | None = None) -> Path | None:
    """Включает журнал (один раз за запуск). Возвращает путь файла; None — писать некуда (молча живём без него)."""
    global _ready
    if _ready:
        return getattr(log, "path", None)
    _ready = True
    log.setLevel(logging.INFO)
    log.propagate = False
    for p in (path or LOG_PATH, Path(tempfile.gettempdir()) / "sherpa-pet.log"):  # папка только для чтения → temp
        try:
            h = logging.handlers.RotatingFileHandler(p, maxBytes=LOG_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8")
        except OSError:
            continue
        h.setFormatter(logging.Formatter(FORMAT))
        log.addHandler(h)
        log.path = p  # type: ignore[attr-defined]
        break
    else:
        return None
    prev_hook, prev_thread_hook = sys.excepthook, threading.excepthook

    def on_exc(t, v, tb):
        log.critical("необработанное исключение", exc_info=(t, v, tb))
        prev_hook(t, v, tb)

    def on_thread_exc(args):
        log.critical("исключение в потоке %s", getattr(args.thread, "name", "?"),
                     exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
        prev_thread_hook(args)

    sys.excepthook, threading.excepthook = on_exc, on_thread_exc
    return log.path  # type: ignore[attr-defined]


def exc_info(e: BaseException):
    return (type(e), e, e.__traceback__)


# --- сведения об окружении ---
def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def version_text() -> str:
    try:
        v = VERSION_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        v = ""
    head = ""
    try:  # клон git: хеш коммита без запуска git
        ref = (ROOT / ".git" / "HEAD").read_text(encoding="utf-8").strip()
        head = (ROOT / ".git" / ref[5:]).read_text(encoding="utf-8").strip()[:9] if ref.startswith("ref:") else ref[:9]
    except OSError:
        pass
    return " · ".join(x for x in (v and f"версия {v}", head and f"git {head}") if x) or "версия неизвестна"


def package_versions(names=PACKAGES) -> dict[str, str]:
    from importlib import metadata

    out = {}
    for n in names:
        try:
            out[n] = metadata.version(n)
        except metadata.PackageNotFoundError:
            out[n] = "—"
    return out


def audio_devices() -> str:
    """Микрофоны по данным PortAudio. Ошибка — тоже текст: так видно, что звук недоступен."""
    try:
        import sounddevice as sd

        lines = []
        try:
            default = sd.default.device[0]
        except Exception:  # noqa: BLE001
            default = None
        for i, d in enumerate(sd.query_devices()):
            if d.get("max_input_channels", 0) > 0:
                lines.append(f"{'*' if i == default else ' '} [{i}] {d['name']} (вход: {d['max_input_channels']}, "
                             f"{int(d.get('default_samplerate', 0))} Гц)")
        return "\n".join(lines) or "входных устройств нет"
    except Exception as e:  # noqa: BLE001
        return f"недоступно: {type(e).__name__}: {e}"


def safe_prefs(prefs: dict) -> dict:
    """Настройки без личного текста: словарь замен и список чатов — только длиной."""
    out = dict(prefs)
    for k in ("dictation_words", "dictation_chat_apps"):
        if isinstance(out.get(k), str):
            out[k] = f"<{len(out[k])} знаков>"
    return out


def system_info(prefs: dict | None = None) -> str:
    wv = getattr(sys, "getwindowsversion", None)
    lines = [
        f"Sherpa: {version_text()}",
        f"Папка: {ROOT}",
        f"Python: {sys.version.split()[0]} ({platform.architecture()[0]}) {sys.executable}",
        f"Windows: {platform.platform()} · сборка {wv().build if wv else '?'} · {platform.machine()}",
        f"Права: {'администратор' if is_admin() else 'обычный пользователь'}",
        f"Кодировка ФС: {sys.getfilesystemencoding()}, ASCII-путь к папке: {str(ROOT).isascii()}",
        "Пакеты: " + ", ".join(f"{k} {v}" for k, v in package_versions().items()),
    ]
    if prefs is not None:
        lines.append("Настройки: " + json.dumps(safe_prefs(prefs), ensure_ascii=False))
    return "\n".join(lines)


def startup(prefs: dict) -> None:
    """Блок в начале каждого запуска: по нему видно, на чём работаем."""
    log.info("=" * 60)
    for line in system_info(prefs).splitlines():
        log.info(line)

    def mics():  # PortAudio грузится не мгновенно — в фоне
        log.info("Микрофоны:\n%s", audio_devices())

    threading.Thread(target=mics, daemon=True, name="log-audio").start()


# --- отчёт для поддержки ---
def _tail(path: Path, lines: int) -> str:
    try:
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - lines * 400))  # строки журнала короткие; с запасом
            data = f.read()
    except OSError:
        return ""
    return "\n".join(data.decode("utf-8", "replace").splitlines()[-lines:])


def processes() -> str:
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, timeout=10,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError) as e:
        return f"tasklist не вышел: {e}"
    rows = out.decode("cp866", "replace").splitlines()
    keep = [r for r in rows if any(w in r.lower() for w in WATCH_PROCS)]
    return "\n".join(keep) or "ни одного из: " + ", ".join(WATCH_PROCS)


def report_dir() -> Path:
    desktop = Path(os.environ.get("USERPROFILE", "")) / "Desktop"
    return desktop if desktop.is_dir() else ROOT


def build_report(prefs: dict | None = None, status: str = "", dest: Path | None = None) -> Path:
    """Собирает zip с журналами и сведениями. status — живое состояние диктовки (Dictation.status())."""
    dest = dest or report_dir()
    dest.mkdir(parents=True, exist_ok=True)
    out = dest / f"sherpa-report-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    info = "\n\n".join([
        system_info(prefs),
        "Состояние диктовки: " + (status or "не загружена"),
        "Микрофоны:\n" + audio_devices(),
        "Программы:\n" + processes(),
    ])
    pk = "\n".join(sorted(_all_packages()))
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("info.txt", info)
        z.writestr("packages.txt", pk)
        z.writestr("brain-log-tail.txt", _tail(BRAIN_LOG, BRAIN_TAIL_LINES))
        base = Path(getattr(log, "path", LOG_PATH))
        for p in [base, *(base.with_name(f"{base.name}.{i}") for i in range(1, LOG_BACKUPS + 1))]:
            if p.exists():
                z.write(p, p.name)
        if prefs is not None:
            z.writestr("settings.json", json.dumps(safe_prefs(prefs), ensure_ascii=False, indent=1))
    log.info("отчёт собран: %s", out)
    return out


def _all_packages() -> list[str]:
    from importlib import metadata

    return [f"{d.metadata['Name']}=={d.version}" for d in metadata.distributions() if d.metadata["Name"]]
