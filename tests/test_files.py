"""Поиск файлов (brain/files.py): индекс Windows подменён, обход — по временной папке."""
from datetime import datetime
from pathlib import Path

import pytest

from brain import db as db_mod
from brain import files


def test_words_drop_sql_quotes():
    assert files.words_of("отчёт 'март'; DROP \"x\"") == ["отчёт", "март", "DROP", "x"]
    assert files.words_of("a b c d e f g") == ["a", "b", "c", "d", "e"]


def test_whole_words():
    assert files.whole_words(["лот"], "Sherpa_лот_1.docx")
    assert not files.whole_words(["лот"], "Отзыв по пилоту.pdf")


def test_resolve_folder_aliases():
    assert files.resolve_folder("") is None
    assert files.resolve_folder("Загрузки") == Path.home() / "Downloads"
    assert files.resolve_folder("D:/x") == Path("D:/x")


def test_skipped_service_dirs():
    assert files.skipped(r"C:\Users\me\AppData\Local\x.txt")
    assert files.skipped(r"C:\Users\me\.ssh\id_rsa")
    assert not files.skipped(r"C:\Users\me\Documents\отчёт.docx")


def test_index_sql():
    sql = files.index_sql(["отчёт", "март"], False, Path("D:/Проекты"))
    assert "System.FileName LIKE '%отчёт%' AND System.FileName LIKE '%март%'" in sql
    assert "SCOPE='file:D:/Проекты'" in sql
    assert "CONTAINS(*, '\"отчёт*\" AND \"март*\"')" in files.index_sql(["отчёт", "март"], True, None)


@pytest.fixture
def tree(tmp_path):
    (tmp_path / "Отчёт март.docx").write_text("x", encoding="utf-8")
    (tmp_path / "отчёт апрель.txt").write_text("y", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "отчёт.txt").write_text("скрыт", encoding="utf-8")
    (tmp_path / "Отчёты").mkdir()
    return tmp_path


def test_walk_finds_by_name_and_skips_hidden(tree):
    hits, full, seen = files.walk(["отчёт"], tree)
    names = sorted(Path(h.path).name for h in hits)
    assert full and names == ["Отчёт март.docx", "Отчёты", "отчёт апрель.txt"]
    assert any(h.is_dir for h in hits)


def test_walk_stops_on_budget(tree):
    hits, full, _ = files.walk(["отчёт"], tree, budget_s=-1)
    assert not full


def test_find_falls_back_to_walk(tree, monkeypatch):
    monkeypatch.setattr(files, "search_index", lambda *a: [])  # папка не в индексе
    out = files.find("март", folder=str(tree))
    assert "Отчёт март.docx" in out and "апрель" not in out


def test_find_index_unavailable(monkeypatch):
    def boom(*a):
        raise OSError("нет службы")

    monkeypatch.setattr(files, "search_index", boom)
    assert "недоступен" in files.find("отчёт")


def test_find_formats_index_hits(monkeypatch):
    hits = [files.Hit(r"C:\u\пилот.pdf", datetime(2026, 11, 25, 15, 0), 2048, False),
            files.Hit(r"C:\u\лот_1.docx", datetime(2026, 11, 1, 9, 0), 3 * 1024 * 1024, False)]
    monkeypatch.setattr(files, "search_index", lambda *a: list(hits))
    out = files.find("лот")
    assert r"- 01.11.2026 09:00 · 3,0 МБ · C:\u\лот_1.docx" in out  # «лот» с начала слова
    assert "пилот.pdf" not in out and "Ещё 1+" in out  # «лот» внутри «пилот» — только счётчик
    only_inside = files.find("ило")  # целых слов нет — показываем что есть
    assert "пилот.pdf" in only_inside and "2,0 КБ" in only_inside


def test_find_errors():
    assert "нет слов" in files.find("  ")
    assert "нет" in files.find("x", folder="Q:/нет-такой-папки")


def test_db_adds_tools_column_to_old_base(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    old = db_mod.SCHEMA.replace(",\n  tools          TEXT                       -- инструменты, которые звала нейронка: «now, calc»", "")
    assert "tools" not in old
    sqlite3.connect(path).executescript(old)
    d = db_mod.Db(path)
    cols = {r[1] for r in d.conn.execute("PRAGMA table_info(requests)")}
    assert "tools" in cols
