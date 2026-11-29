# -*- coding: utf-8 -*-
"""Озвучка ответов пса: просим мозг синтезировать речь (/speak) и проигрываем WAV.

Речь идёт потоком по предложениям: пока нейронка ещё пишет ответ, каждое готовое предложение сразу уходит на
синтез, и пёс начинает говорить с первого (begin → feed(дельты) → end). Синтез идёт в фоне (_Worker), по одному
предложению, чтобы порядок не перепутался; играет главный поток: winsound проигрывает из файла асинхронно
(из памяти асинхронно нельзя), следующий кусок включается по таймеру, когда кончился предыдущий.
Новый вопрос, запись голоса или закрытие обрывают речь (stop); запоздавший синтез по номеру gen не играется.
"""
from __future__ import annotations

import io
import os
import re
import tempfile
import wave
from collections import deque
from pathlib import Path

try:
    import winsound
except ImportError:  # не Windows — озвучки нет
    winsound = None

MAX_SPOKEN = 900  # всего знаков за один ответ (как [tts] max_chars у мозга): дальше не читаем
MIN_SENTENCE = 15  # короче («Да.», «1.») склеиваем со следующим: на коротком обрывке речь звучит рублено
GAP_MS = 40  # запас к длине куска перед включением следующего (таймер Tk неточен)
_BOUNDARY = re.compile(r"[.!?…]+\s|\n")


def play_file(path: Path) -> None:
    if winsound is not None:
        winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)


def stop_playback() -> None:
    if winsound is not None:
        winsound.PlaySound(None, winsound.SND_PURGE)


def take_sentences(buf: str) -> tuple[list[str], str]:
    """Из накопленного текста — законченные предложения и остаток (конец предложения ещё не пришёл)."""
    out, start = [], 0
    for m in _BOUNDARY.finditer(buf):
        piece = buf[start : m.end()].strip()
        if len(piece) >= MIN_SENTENCE:
            out.append(piece)
            start = m.end()
    return out, buf[start:]


def wav_seconds(wav: bytes) -> float:
    try:
        with wave.open(io.BytesIO(wav), "rb") as w:
            return w.getnframes() / w.getframerate()
    except (wave.Error, EOFError, ZeroDivisionError):
        return 0.0


class Speaker:
    """client.speak(text, voice) → bytes WAV; worker.run(fn, on_ok, on_err) — как у _Worker (результат в главный поток);
    after(мс, f) → id и after_cancel(id) — таймеры Tk (root.after). Без after куски не сменяют друг друга сами."""

    def __init__(self, client, worker, on_error=None, play=play_file, stop=stop_playback, tmp_dir: Path | None = None,
                 after=None, after_cancel=None):
        self.client, self.worker, self.on_error = client, worker, on_error
        self._play, self._stop = play, stop
        self._after, self._after_cancel = after, after_cancel
        self.tmp_dir = Path(tmp_dir or tempfile.gettempdir())
        self.gen = 0  # номер последней просьбы: ответ мозга с меньшим номером уже не нужен
        self.voice: str | None = None
        self._reset()
        self._files: list[Path] = []
        self._timer = None

    def _reset(self) -> None:
        self._buf = ""  # пришло, но предложение ещё не закончилось
        self._fed = 0  # сколько знаков пришло всего
        self._spoken = 0  # сколько знаков отдано на синтез
        self._pending: deque[str] = deque()  # предложения, ждущие синтеза
        self._ready: deque[bytes] = deque()  # готовый звук, ждущий очереди
        self._synth = False  # идёт синтез
        self._playing = False
        self._broken = False  # синтез упал — дальше не пытаемся
        self._n = 0

    @property
    def busy(self) -> bool:
        """Что-то ещё синтезируется или ждёт очереди."""
        return self._synth or bool(self._pending) or bool(self._ready)

    # --- вход ---
    def begin(self, voice: str | None = None) -> None:
        """Новая речь: обрывает прошлую и ждёт текст через feed()/end()."""
        self.stop()
        self.voice = voice

    def feed(self, text: str) -> None:
        """Очередной кусок текста ответа (дельта из потока нейронки)."""
        self._fed += len(text)
        self._buf += text
        sentences, self._buf = take_sentences(self._buf)
        for s in sentences:
            self._enqueue(s)
        self._pump()

    def end(self, full_text: str = "") -> None:
        """Ответ закончился: дочитываем хвост. Если дельт не было вовсе (старый мозг) — читаем full_text."""
        if self._fed == 0 and full_text.strip():
            self._buf = full_text
        sentences, rest = take_sentences(self._buf)  # целый ответ без дельт тоже читаем по предложениям
        self._buf = ""
        for s in sentences:
            self._enqueue(s)
        if rest.strip():
            self._enqueue(rest.strip())
        self._pump()

    def speak(self, text: str, voice: str | None = None) -> None:
        """Готовый текст целиком (проба голоса в меню)."""
        self.begin(voice)
        self.feed(text)
        self.end()

    def warm(self) -> None:
        """Попросить мозг заранее загрузить модель (человек начал записывать вопрос)."""
        self.worker.run(self.client.speak_warm, lambda _: None, lambda _: None)

    def stop(self) -> None:
        """Обрывает речь и отменяет синтез, который ещё идёт."""
        self.gen += 1
        self._reset()
        if self._timer is not None and self._after_cancel:
            self._after_cancel(self._timer)
        self._timer = None
        try:
            self._stop()
        except Exception:  # noqa: BLE001 — остановить нечего
            pass
        self._cleanup()

    # --- внутреннее ---
    def _enqueue(self, sentence: str) -> None:
        if self._spoken and self._spoken + len(sentence) > MAX_SPOKEN:  # длиннее лимита не читаем
            return
        self._spoken += len(sentence)
        self._pending.append(sentence)

    def _pump(self) -> None:
        """Запустить синтез следующего предложения, если предыдущее готово."""
        if self._synth or self._broken or not self._pending:
            return
        text, gen = self._pending.popleft(), self.gen
        self._synth = True
        self.worker.run(lambda: self.client.speak(text, self.voice), lambda wav: self._synth_done(gen, wav),
                        lambda e: self._synth_failed(gen, e))

    def _synth_done(self, gen: int, wav: bytes) -> None:
        if gen != self.gen:
            return
        self._synth = False
        self._ready.append(wav)
        self._play_next()
        self._pump()

    def _synth_failed(self, gen: int, e: Exception) -> None:
        if gen != self.gen:
            return
        self._synth, self._broken = False, True
        self._pending.clear()
        if self.on_error:
            self.on_error(e)

    def _play_next(self) -> None:
        if self._playing or not self._ready:
            return
        wav, gen = self._ready.popleft(), self.gen
        self._n += 1
        path = self.tmp_dir / f"sherpa-speech-{os.getpid()}-{gen}-{self._n}.wav"
        prev = self._files[-1] if self._files else None
        try:
            path.write_bytes(wav)
            self._files.append(path)
            self._play(path)  # новый звук обрывает предыдущий, но тот к этому моменту уже доигран
        except Exception as e:  # noqa: BLE001
            self._synth_failed(gen, e)
            return
        if prev is not None:
            try:
                prev.unlink()
                self._files.remove(prev)
            except (OSError, ValueError):
                pass
        self._playing = True
        if self._after:
            self._timer = self._after(int(wav_seconds(wav) * 1000) + GAP_MS, lambda: self._chunk_done(gen))

    def _chunk_done(self, gen: int) -> None:
        if gen != self.gen:
            return
        self._timer, self._playing = None, False
        self._play_next()

    def _cleanup(self) -> None:
        """Удаляет файлы прошлых озвучек (играть их уже нечему: stop() только что оборвал звук)."""
        for p in self._files:
            try:
                p.unlink()
            except OSError:
                pass
        self._files.clear()
