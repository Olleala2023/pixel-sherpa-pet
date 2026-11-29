"""Озвучка ответов: Silero v5 (русский) через PyTorch, локально и на процессоре.

Модель грузится при первой озвучке и выгружается после простоя (как распознавание речи, см. stt.py).
Вызовы синтеза последовательные — их сериализует сервер через asyncio.Lock.
Текст перед озвучкой чистится (prepare_text): разметка, ссылки, эмодзи убираются, числа и время — словами.
"""
from __future__ import annotations

import gc
import io
import logging
import re
import time
import wave

import numpy as np

from .config import Config

log = logging.getLogger("brain.tts")
SR = 48000
SPEAKERS = ("xenia", "eugene")  # голоса, которые предлагает пёс в меню
ALL_SPEAKERS = ("xenia", "eugene", "kseniya", "baya", "aidar")  # что умеет модель v5_ru
CHUNK_CHARS = 350  # Silero надёжно читает фразу до ~1000 знаков; режем короче, речь стартует раньше и ровнее
PAUSE_S = 0.12  # тишина между кусками


class TtsUnavailable(Exception):
    """Озвучить нельзя: нет модели или PyTorch. code/message уходят псу как есть."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


# --- подготовка текста -------------------------------------------------------------------------------------------

_CODE_BLOCK = re.compile(r"```.*?```", re.S)
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_URL = re.compile(r"https?://\S+|www\.\S+")
_BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+", re.M)
_TIME = re.compile(r"\b(\d{1,2}):(\d{2})\b")
_PERCENT = re.compile(r"(\d+)\s?%")
_DECIMAL = re.compile(r"\b(\d+)[.,](\d+)\b")
_INT = re.compile(r"\d+")
# оставляем буквы, цифры и знаки, которые Silero понимает; остальное (эмодзи, стрелки, звёздочки) — пробел
_UNSPEAKABLE = re.compile(r"[^0-9A-Za-zА-Яа-яЁё\s.,!?:;()\-—–…«»\"']")
_ENDS = ".!?…"


def _words(n: int) -> str:
    try:
        from num2words import num2words

        return num2words(n, lang="ru")
    except Exception:  # noqa: BLE001 — нет num2words: цифры остаются как есть
        return str(n)


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(n) % 100
    if 11 <= n <= 19:
        return many
    n %= 10
    return one if n == 1 else few if 2 <= n <= 4 else many


def _time_words(m: re.Match) -> str:
    h, mi = int(m[1]), int(m[2])
    if h > 23 or mi > 59:
        return m[0]
    if mi == 0:
        return f"{_words(h)} {_plural(h, 'час', 'часа', 'часов')}"
    return f"{_words(h)} {'ноль ' if mi < 10 else ''}{_words(mi)}"


def _decimal_words(m: re.Match) -> str:
    frac = m[2]
    zeros = len(frac) - len(frac.lstrip("0"))
    tail = _words(int(frac)) if frac.strip("0") else ""
    return f"{_words(int(m[1]))} запятая {'ноль ' * zeros}{tail}".strip()


def prepare_text(text: str) -> str:
    """Ответ нейронки → то, что можно читать вслух. Пустая строка — читать нечего."""
    t = _CODE_BLOCK.sub(" ", text)
    t = _LINK.sub(r"\1", t)
    t = _URL.sub("ссылка", t)
    t = t.replace("`", "")
    t = _BULLET.sub("", t)
    t = _TIME.sub(_time_words, t)
    t = _PERCENT.sub(lambda m: f"{_words(int(m[1]))} {_plural(int(m[1]), 'процент', 'процента', 'процентов')}", t)
    t = _DECIMAL.sub(_decimal_words, t)
    t = _INT.sub(lambda m: _words(int(m[0])), t)
    t = t.replace("—", ",").replace("–", ",")
    t = _UNSPEAKABLE.sub(" ", t)
    lines = []
    for ln in t.splitlines():  # перевод строки — граница фразы
        ln = re.sub(r"\s+", " ", ln).strip(" ,;")
        if ln:
            lines.append(ln if ln[-1] in _ENDS + ":" else ln + ".")  # после двоеточия точка не нужна
    return re.sub(r"\s+([.,!?:;…])", r"\1", " ".join(lines)).strip()  # «**слово**!» → «слово!», без пробела перед знаком


def cut_for_speech(text: str, max_chars: int) -> str:
    """Не длиннее max_chars; режем по концу предложения, чтобы фраза не оборвалась на полуслове."""
    if len(text) <= max_chars:
        return text
    head = text[:max_chars]
    ends = [m.end() for m in re.finditer(r"[.!?…](?=\s|$)", head)]
    return head[: ends[-1]].strip() if ends else head.rsplit(" ", 1)[0].strip()


def split_chunks(text: str, limit: int = CHUNK_CHARS) -> list[str]:
    """Готовый текст → куски до limit знаков по границам предложений (слишком длинное — по запятым и пробелам)."""
    pieces: list[str] = []
    for s in re.split(r"(?<=[.!?…])\s+", text):
        while len(s) > limit:
            cut = max(s.rfind(", ", 0, limit), s.rfind(" ", 0, limit))
            cut = cut if cut > 0 else limit
            pieces.append(s[: cut + 1].strip())
            s = s[cut + 1 :].strip()
        if s:
            pieces.append(s)
    chunks: list[str] = []
    for p in pieces:
        if chunks and len(chunks[-1]) + 1 + len(p) <= limit:
            chunks[-1] += " " + p
        else:
            chunks.append(p)
    return chunks


def to_wav(pcm: np.ndarray, sr: int = SR) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.astype(np.int16).tobytes())
    return buf.getvalue()


# --- модель -----------------------------------------------------------------------------------------------------

class Tts:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.model = None
        self.last_used = 0.0

    @property
    def loaded(self) -> bool:
        return self.model is not None

    @property
    def model_exists(self) -> bool:
        return self.cfg.tts_model.exists()

    def _load(self) -> None:
        if not self.model_exists:
            raise TtsUnavailable("no_tts_model", "Нет модели озвучки — запусти tools/download_tts.py "
                                                 f"(ждём файл {self.cfg.tts_model}).")
        try:
            import torch
        except ImportError:
            raise TtsUnavailable("no_torch", "Для озвучки нужен PyTorch: pip install -r requirements-tts.txt") from None
        t0 = time.perf_counter()
        torch.set_num_threads(max(1, self.cfg.tts_threads))
        # файл открываем сами: C++-читатель PyTorch не находит путь с кириллицей («...\ЭмодзиДляТелеги\...»)
        with open(self.cfg.tts_model, "rb") as f:
            model = torch.package.PackageImporter(f).load_pickle("tts_models", "model")
        model.to("cpu")
        model.apply_tts(text="проверка.", speaker=self.cfg.tts_speaker, sample_rate=SR)  # прогрев: первый вызов медленный
        self.model = model
        log.info("Silero загружена за %.2f с: %s", time.perf_counter() - t0, self.cfg.tts_model.name)

    def ensure_loaded(self) -> None:
        """Прогрев: загрузить модель заранее (пёс просит, когда человек начал говорить). Блокирующий."""
        if self.model is None:
            self._load()
        self.last_used = time.monotonic()  # и не дать выгрузиться: сейчас будет ответ

    def unload(self) -> None:
        if self.model is not None:
            self.model = None
            gc.collect()
            log.info("Silero выгружена после простоя")

    def maybe_unload(self) -> None:
        if self.model is not None and time.monotonic() - self.last_used > self.cfg.tts_idle_unload_s:
            self.unload()

    def synthesize(self, text: str, speaker: str | None = None) -> bytes:
        """Подготовленный текст (см. prepare_text) → WAV 48 кГц, 16 бит, моно. Блокирующий."""
        if self.model is None:
            self._load()
        self.last_used = time.monotonic()  # загрузка могла занять секунды — отсчёт простоя с этого момента
        speaker = speaker or self.cfg.tts_speaker
        parts: list[np.ndarray] = []
        gap = np.zeros(int(PAUSE_S * SR), dtype=np.float32)
        for chunk in split_chunks(text):
            try:
                audio = self.model.apply_tts(text=chunk, speaker=speaker, sample_rate=SR,
                                             put_accent=True, put_yo=True)
            except Exception as e:  # noqa: BLE001 — один непрочитываемый кусок не должен ронять весь ответ
                log.warning("кусок не озвучен (%s): %r", e, chunk[:60])
                continue
            parts += [audio.detach().cpu().numpy().astype(np.float32), gap]
        self.last_used = time.monotonic()
        if not parts:
            raise TtsUnavailable("nothing_to_say", "Нечего было озвучивать.")
        pcm = np.clip(np.concatenate(parts[:-1]), -1.0, 1.0) * 32767
        return to_wav(pcm)
