# -*- coding: utf-8 -*-
"""Проверка установки: всё ли на месте после обновления или чистой установки — и чем докомплектовать.

Ищет три вещи (по порядку важности):
- пакеты из requirements.txt (обновление доставляет их, только если файл изменился, — это страховка);
- модель распознавания речи GigaAM (иначе голосом спросить нельзя);
- озвучка ответов: PyTorch + num2words + модель Silero (необязательна, предлагается, пока в меню включена «Озвучка»).

Каждая находка — Problem со списком шагов (команды Python), которые её чинят. Пёс показывает облачко с кнопкой
«Установить» и выполняет шаги в фоне (run_steps). Одну и ту же находку автоматически предлагаем один раз —
запоминает sherpa-selfcheck.json; из меню проверить можно в любой момент.
Модуль без Tk: его зовут из фонового потока пса, а тесты — напрямую.
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import tomllib
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path

from .updater import NO_WINDOW, python_exe

ROOT = Path(__file__).resolve().parent.parent
BRAIN_DIR = ROOT / "brain"
STATE_FILE = "sherpa-selfcheck.json"  # какой набор находок уже показывали
STEP_TIMEOUT_S = 1800  # PyTorch и модели большие: полчаса на шаг

DEFAULT_STT = "models/gigaam-v3-e2e/model.int8.onnx"
DEFAULT_TTS = "models/silero/v5_ru.pt"


class SelfCheckError(Exception):
    pass


@dataclass
class Problem:
    key: str                  # packages / stt / tts
    title: str                # что не хватает, одной строкой
    hint: str                 # размер и зачем
    steps: list[list[str]] = field(default_factory=list)  # аргументы после python.exe
    needs_restart: bool = False  # после починки нужен перезапуск пса (новые пакеты)


def _model_paths(root: Path = ROOT) -> tuple[Path, Path, bool]:
    """Пути модели речи и озвучки и «озвучка включена» — из brain/config.toml (если он есть), иначе по умолчанию.
    Конфиг только читаем: load_config() создал бы его заново."""
    stt, tts, enabled = DEFAULT_STT, DEFAULT_TTS, True
    try:
        raw = tomllib.loads((root / "brain" / "config.toml").read_text(encoding="utf-8"))
        stt = str(raw.get("gigaam", {}).get("model", stt))
        tts = str(raw.get("tts", {}).get("model", tts))
        enabled = bool(raw.get("tts", {}).get("enabled", True))
    except (OSError, ValueError):
        pass

    def abs_(p: str) -> Path:
        q = Path(p)
        return q if q.is_absolute() else root / "brain" / q

    return abs_(stt), abs_(tts), enabled


def _package_names(req: Path) -> list[str]:
    names = []
    for line in req.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        m = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", line)
        if m:
            names.append(m.group(0))
    return names


def _missing_packages(req: Path) -> list[str]:
    if not req.exists():
        return []
    out = []
    for name in _package_names(req):
        try:
            metadata.version(name)
        except metadata.PackageNotFoundError:
            out.append(name)
    return out


def _importable(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def find_problems(root: Path = ROOT, speak: bool = True) -> list[Problem]:
    """speak — в меню пса включена озвучка; выключил — про неё не напоминаем."""
    out: list[Problem] = []
    missing = _missing_packages(root / "requirements.txt")
    if missing:
        names = ", ".join(missing[:4]) + ("…" if len(missing) > 4 else "")
        out.append(Problem("packages", f"пакеты: {names}", "нужны для работы пса и мозга",
                           [["-m", "pip", "install", "-q", "-r", "requirements.txt"]], needs_restart=True))
    stt, tts, tts_enabled = _model_paths(root)
    if not stt.exists():
        out.append(Problem("stt", "модель распознавания речи",
                           "без неё голосом спросить нельзя, около 225 МБ", [["tools/download_model.py"]]))
    if speak and tts_enabled:
        steps: list[list[str]] = []
        if not (_importable("torch") and _importable("num2words")):
            steps.append(["-m", "pip", "install", "-q", "-r", "requirements-tts.txt"])
        if not tts.exists():
            steps.append(["tools/download_tts.py"])
        if steps:
            out.append(Problem("tts", "озвучка ответов", "пёс будет читать ответы вслух, около 350 МБ", steps))
    return out


def describe(problems: list[Problem]) -> tuple[str, str]:
    """(текст облачка, подсказка под ним)."""
    text = "Не хватает:\n" + "\n".join(f"• {p.title}" for p in problems)
    return text, "; ".join(p.hint for p in problems[:2]) + ("…" if len(problems) > 2 else "")


def run_steps(problems: list[Problem], root: Path = ROOT, on_step=None) -> bool:
    """Выполняет шаги починки по очереди тем же Python, что и пёс. on_step(problem) — перед началом находки.
    Первый же сбой — SelfCheckError с хвостом вывода. True — нужен перезапуск пса."""
    py = str(python_exe())
    for p in problems:
        if on_step:
            on_step(p)
        for args in p.steps:
            try:
                r = subprocess.run([py, *args], cwd=str(root), capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", timeout=STEP_TIMEOUT_S, creationflags=NO_WINDOW)
            except (OSError, subprocess.TimeoutExpired) as e:
                raise SelfCheckError(f"{p.title}: {e}") from None
            if r.returncode != 0:
                tail = (r.stderr or r.stdout).strip().replace("\r", "\n").splitlines()[-1:] or ["без подробностей"]
                raise SelfCheckError(f"{p.title}: {tail[0][-200:]}")
    return any(p.needs_restart for p in problems)


# ---------- «этот набор уже показывали» ----------

def _signature(problems: list[Problem]) -> str:
    return ",".join(sorted(p.key for p in problems))


def already_shown(problems: list[Problem], root: Path = ROOT) -> bool:
    try:
        return json.loads((root / STATE_FILE).read_text(encoding="utf-8")).get("shown") == _signature(problems)
    except (OSError, ValueError):
        return False


def mark_shown(problems: list[Problem], root: Path = ROOT) -> None:
    try:
        (root / STATE_FILE).write_text(json.dumps({"shown": _signature(problems)}), encoding="utf-8")
    except OSError:
        pass
