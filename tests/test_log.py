"""Журнал питомца и отчёт для поддержки (sherpa/log.py). Боевые журналы и настройки не трогаем."""
import json
import logging
import sys
import threading
import zipfile

import pytest

from sherpa import log as slog
from sherpa import paste


@pytest.fixture
def fresh_log(tmp_path, monkeypatch):
    """Чистый журнал во временной папке; хуки исключений и обработчики возвращаются на место."""
    saved = (sys.excepthook, threading.excepthook, list(slog.log.handlers), slog.log.propagate, slog.log.level)
    monkeypatch.setattr(slog, "_ready", False)
    monkeypatch.setattr(slog, "LOG_PATH", tmp_path / "sherpa-pet.log")
    monkeypatch.setattr(slog, "BRAIN_LOG", tmp_path / "brain.log")
    monkeypatch.setattr(slog, "VERSION_PATH", tmp_path / ".sherpa-version")
    monkeypatch.setattr(slog, "processes", lambda: "python.exe")
    monkeypatch.setattr(slog, "audio_devices", lambda: "* [1] Микрофон")
    for h in list(slog.log.handlers):
        slog.log.removeHandler(h)
    yield tmp_path
    for h in list(slog.log.handlers):
        h.close()
        slog.log.removeHandler(h)
    for h in saved[2]:
        slog.log.addHandler(h)
    sys.excepthook, threading.excepthook = saved[0], saved[1]
    slog.log.propagate, slog.log.level = saved[3], saved[4]


def flush():
    for h in slog.log.handlers:
        h.flush()


def test_setup_writes_file_and_catches_unhandled(fresh_log):
    path = slog.setup()
    assert path == fresh_log / "sherpa-pet.log"
    logging.getLogger("sherpa.dictation").info("привет из диктовки")
    try:
        raise ValueError("сломалось тут")
    except ValueError:
        sys.excepthook(*sys.exc_info())  # как будто необработанное исключение
    flush()
    text = path.read_text(encoding="utf-8")
    assert "привет из диктовки" in text
    assert "sherpa.dictation" in text
    assert "необработанное исключение" in text and "ValueError: сломалось тут" in text


def test_setup_is_idempotent(fresh_log):
    slog.setup()
    n = len(slog.log.handlers)
    slog.setup()
    assert len(slog.log.handlers) == n == 1


def test_startup_block_has_environment_and_no_texts(fresh_log):
    path = slog.setup()
    slog.startup({"dictation_words": "секретное слово", "dictation_chat_apps": "telegram", "dictation_key": "LAlt"})
    flush()
    text = path.read_text(encoding="utf-8")
    assert "Python:" in text and "Windows:" in text and "Пакеты:" in text
    assert "LAlt" in text
    assert "секретное слово" not in text  # словарь замен — личное: только длина
    assert "<15 знаков>" in text


def test_version_text(fresh_log):
    (fresh_log / ".sherpa-version").write_text("abc1234def\n", encoding="utf-8")
    assert "версия abc1234def" in slog.version_text()


def test_report_zip(fresh_log, tmp_path):
    slog.setup()
    logging.getLogger("sherpa.paste").warning("Ctrl+V не ушёл: тест")
    flush()
    (fresh_log / "brain.log").write_text("\n".join(f"строка {i}" for i in range(2000)), encoding="utf-8")
    out = slog.build_report({"dictation_words": "приватный словарь", "dictation": True},
                            status="хук стоит True", dest=tmp_path / "out")
    assert out.parent == tmp_path / "out" and out.name.startswith("sherpa-report-")
    with zipfile.ZipFile(out) as z:
        names = set(z.namelist())
        assert {"info.txt", "packages.txt", "brain-log-tail.txt", "settings.json", "sherpa-pet.log"} <= names
        info = z.read("info.txt").decode("utf-8")
        assert "хук стоит True" in info and "python.exe" in info and "Микрофон" in info
        tail = z.read("brain-log-tail.txt").decode("utf-8").splitlines()
        assert len(tail) == slog.BRAIN_TAIL_LINES and tail[-1] == "строка 1999"
        assert "Ctrl+V не ушёл: тест" in z.read("sherpa-pet.log").decode("utf-8")
        everything = b"".join(z.read(n) for n in names).decode("utf-8", "replace")
        assert "приватный словарь" not in everything
        assert json.loads(z.read("settings.json"))["dictation"] is True


def test_report_without_logs_still_builds(fresh_log, tmp_path):
    out = slog.build_report(None, dest=tmp_path / "r")  # ни журнала пса, ни мозга, ни настроек
    with zipfile.ZipFile(out) as z:
        assert "info.txt" in z.namelist()
        assert z.read("brain-log-tail.txt") == b""


def test_describe_empty_window():
    assert paste.describe(0) == "окна нет"
