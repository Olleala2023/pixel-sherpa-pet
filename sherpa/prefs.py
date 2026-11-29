# -*- coding: utf-8 -*-
"""Настройки пса, которые он помнит между запусками: размер, галочки меню и диктовка.

Файл sherpa-settings.json в корне проекта (в git не попадает, обновление его не трогает).
Нет файла или он испорчен — берутся значения по умолчанию; неизвестные и неверные поля отбрасываются.
"""
from __future__ import annotations

import json
from pathlib import Path

PATH = Path(__file__).resolve().parent.parent / "sherpa-settings.json"
DEFAULTS = {"scale": 3, "roaming": True, "sound": True, "bubble": True,
            "dictation": True, "dictation_key": "LAlt", "dictation_mode": "hold", "dictation_clean": True,
            # обработка текста (postprocess.py) и надёжность клавиши
            "dictation_commands": True, "dictation_symbols": True, "dictation_words": "",
            "dictation_rescue": True, "dictation_hold_through": False,
            # чаты: только в программах из списка (по имени программы или заголовку окна)
            "dictation_chat_apps": "telegram", "dictation_chat_enter": False, "dictation_chat_noperiod": False,
            "dictation_chat_lower": False,
            # озвучка ответов на голосовые вопросы (brain/tts.py, Silero) и голос
            "speak": True, "speak_voice": "xenia"}
MODES = ("hold", "toggle")
VOICES = ("xenia", "eugene")  # голоса озвучки в меню; список голосов модели — brain/tts.py
BOOLS = ("roaming", "sound", "bubble", "dictation", "dictation_clean", "dictation_commands", "dictation_symbols",
         "dictation_rescue", "dictation_hold_through", "dictation_chat_enter", "dictation_chat_noperiod",
         "dictation_chat_lower", "speak")
TEXTS = {"dictation_words": 20000, "dictation_chat_apps": 500}  # поле → предельная длина
SCALES = (2, 3, 4, 5)


def load(path: Path | None = None) -> dict:
    out = dict(DEFAULTS)
    try:
        raw = json.loads((path or PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return out
    if not isinstance(raw, dict):
        return out
    if raw.get("scale") in SCALES:
        out["scale"] = raw["scale"]
    for k in BOOLS:
        if isinstance(raw.get(k), bool):
            out[k] = raw[k]
    for k, limit in TEXTS.items():
        if isinstance(raw.get(k), str) and len(raw[k]) <= limit:
            out[k] = raw[k]
    if raw.get("dictation_mode") in MODES:
        out["dictation_mode"] = raw["dictation_mode"]
    if raw.get("speak_voice") in VOICES:
        out["speak_voice"] = raw["speak_voice"]
    if isinstance(raw.get("dictation_key"), str) and 0 < len(raw["dictation_key"]) <= 40:
        out["dictation_key"] = raw["dictation_key"]  # разбирает keyhook.safe_parse, ерунда → левый Alt
    return out


def save(values: dict, path: Path | None = None) -> None:
    """Сохраняет известные поля. Не вышло (папка только для чтения) — молча живём без памяти."""
    data = {k: values[k] for k in DEFAULTS if k in values}
    path = path or PATH
    try:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass
