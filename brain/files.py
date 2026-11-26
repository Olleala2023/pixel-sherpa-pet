"""Поиск файлов на компьютере пользователя для инструмента find_files (brain/tools.py).

Основной путь — индекс Windows Search (служба WSearch, через ADO и pywin32): 10–300 мс, по имени и по тексту
документов, но только в проиндексированных папках (обычно — папка пользователя). Запасной — обход папки
с пределом по времени, только по имени. Только чтение: ничего не открываем и не меняем.
Служебные и скрытые папки (AppData, .ssh, .git, Корзина…) в выдачу не попадают.
"""
from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

log = logging.getLogger("brain.files")

MAX_RESULTS = 10
INDEX_FETCH = 60       # из индекса берём с запасом: часть отсеется фильтром
WALK_BUDGET_S = 5.0    # обход папки без индекса — не дольше
MAX_WORDS = 5
SKIP_DIRS = {"appdata", "$recycle.bin", "system volume information", "windows", "program files",
             "program files (x86)", "programdata", "node_modules", "__pycache__", "site-packages"}
# «Загрузки», «документы» и т.п. — папки пользователя (настоящие имена — английские)
FOLDER_ALIASES = {
    "загрузки": "Downloads", "загрузка": "Downloads", "документы": "Documents", "рабочий стол": "Desktop",
    "изображения": "Pictures", "картинки": "Pictures", "фото": "Pictures", "видео": "Videos", "музыка": "Music",
}


@dataclass
class Hit:
    path: str
    modified: datetime | None
    size: int | None
    is_dir: bool


def words_of(query: str) -> list[str]:
    """Слова запроса без кавычек и спецсимволов SQL: буквы, цифры, точка, дефис, подчёркивание."""
    return re.findall(r"[\w.\-]+", query)[:MAX_WORDS]


def whole_words(words: list[str], name: str) -> bool:
    """Каждое слово запроса начинается в имени с начала слова (после пробела, _, -, точки или с начала)."""
    low = name.lower()
    return all(re.search(r"(?:^|[\W_])" + re.escape(w.lower()), low) for w in words)


def resolve_folder(folder: str) -> Path | None:
    """Папка из слов пользователя: путь как есть или «Загрузки» → C:/Users/<имя>/Downloads. None — везде."""
    f = (folder or "").strip().strip('"')
    if not f:
        return None
    alias = FOLDER_ALIASES.get(f.lower())
    if alias:
        return Path.home() / alias
    return Path(os.path.expandvars(os.path.expanduser(f)))


def skipped(path: str) -> bool:
    """Служебные и скрытые папки (имя с точки) — не показываем."""
    parts = Path(path).parts[1:-1]  # без диска и без самого файла
    return any(p.lower() in SKIP_DIRS or p.startswith(".") for p in parts)


# ---------- индекс Windows Search ----------

def index_sql(words: list[str], in_content: bool, folder: Path | None, top: int = INDEX_FETCH) -> str:
    if in_content:
        terms = " AND ".join(f'"{w}*"' for w in words)
        cond = f"CONTAINS(*, '{terms}')"
    else:
        cond = " AND ".join(f"System.FileName LIKE '%{w}%'" for w in words)
    if folder is not None:
        cond += f" AND SCOPE='file:{folder.as_posix()}'"
    return (f"SELECT TOP {top} System.ItemUrl, System.DateModified, System.Size, System.ItemType "
            f"FROM SystemIndex WHERE {cond} ORDER BY System.DateModified DESC")


def search_index(words: list[str], in_content: bool, folder: Path | None) -> list[Hit]:
    """Запрос к индексу Windows. Исключение — индекс недоступен (нет pywin32, служба выключена)."""
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()  # инструмент работает в чужом потоке — COM нужно включить в нём
    try:
        conn = win32com.client.Dispatch("ADODB.Connection")
        conn.Open("Provider=Search.CollatorDSO;Extended Properties='Application=Windows';")
        rs = win32com.client.Dispatch("ADODB.Recordset")
        rs.Open(index_sql(words, in_content, folder), conn)
        hits: list[Hit] = []
        while not rs.EOF:
            url, mod, size, kind = (rs.Fields.Item(i).Value for i in range(4))
            rs.MoveNext()
            path = str(url or "")
            if not path.startswith("file:"):
                continue
            path = str(Path(path[5:]))
            if skipped(path):
                continue
            hits.append(Hit(path, _dt(mod), int(size) if size is not None else None, kind == "Directory"))
        rs.Close()
        conn.Close()
        return hits
    finally:
        pythoncom.CoUninitialize()


def _dt(v) -> datetime | None:
    try:
        return datetime(v.year, v.month, v.day, v.hour, v.minute)  # pywintypes.datetime — с часовым поясом
    except AttributeError:
        return None


# ---------- запасной путь: обход папки ----------

def walk(words: list[str], root: Path, budget_s: float = WALK_BUDGET_S) -> tuple[list[Hit], bool, int]:
    """Ищет по имени, обходя root. Возвращает (найденное, уложился ли в предел времени, сколько просмотрено)."""
    t_end = time.monotonic() + budget_s
    low = [w.lower() for w in words]
    hits: list[Hit] = []
    seen = 0
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS and not d.startswith(".")]
        for name in dirs + files:
            seen += 1
            if all(w in name.lower() for w in low):
                p = os.path.join(dirpath, name)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                is_dir = name in dirs
                hits.append(Hit(p, datetime.fromtimestamp(st.st_mtime), None if is_dir else st.st_size, is_dir))
        if time.monotonic() > t_end:
            return hits, False, seen
    return hits, True, seen


# ---------- для нейронки ----------

def human_size(n: int | None) -> str:
    if n is None:
        return ""
    for unit, k in (("ГБ", 1 << 30), ("МБ", 1 << 20), ("КБ", 1 << 10)):
        if n >= k:
            return f"{n / k:.1f} {unit}".replace(".", ",")
    return f"{n} Б"


def fmt(hits: list[Hit]) -> list[str]:
    out = []
    for h in hits:
        when = f"{h.modified:%d.%m.%Y %H:%M}" if h.modified else "—"
        what = "папка" if h.is_dir else human_size(h.size)
        out.append(f"- {when} · {what} · {h.path}")
    return out


def find(query: str, in_content: bool = False, folder: str = "") -> str:
    words = words_of(query)
    if not words:
        return "Ошибка: в запросе нет слов для поиска."
    root = resolve_folder(folder)
    if root is not None and not root.is_dir():
        return f"Папки {root} нет."
    where = f"в {root}" if root else "в проиндексированных папках Windows"
    how = "в тексте" if in_content else "в имени"
    note = ""
    try:
        hits = search_index(words, in_content, root)
    except Exception as e:  # noqa: BLE001 — нет pywin32 или служба поиска выключена: обходим папку сами
        log.warning("индекс Windows недоступен: %s", e)
        hits = None
    if not hits and root is not None and not in_content:
        # папка может быть вне индекса (например, другой диск) — ищем по имени обходом
        hits, full, seen = walk(words, root)
        if not full:
            note = f"\n(Обход папки остановлен через {WALK_BUDGET_S:.0f} с, просмотрено {seen}: найдено не всё.)"
    if hits is None:
        return ("Поиск по индексу Windows недоступен. Назови папку, где искать, — поищу в ней по имени файла.")
    if not hits:
        tip = "" if root else " Если файл не в папке пользователя (например, на другом диске), назови папку."
        return f"Ничего не нашёл ({how} «{' '.join(words)}», {where}).{tip}"
    hits.sort(key=lambda h: -(h.modified.timestamp() if h.modified else 0))
    # слово с начала слова в имени («лот» → «лот_1») важнее, чем внутри другого слова («пилот»):
    # если такие есть, показываем только их, остальное — одной строкой
    whole = [h for h in hits if in_content or whole_words(words, Path(h.path).name)]
    inside = len(hits) - len(whole)
    if whole and inside:
        hits = whole
    shown = hits[:MAX_RESULTS]
    more = f"\nПоказаны {len(shown)} самых свежих из {len(hits)}{'+' if len(hits) >= INDEX_FETCH else ''}." \
        if len(hits) > len(shown) else ""
    if whole and inside:
        more += f"\nЕщё {inside}+ — где «{' '.join(words)}» внутри другого слова; не показаны."
    return (f"Найдено ({how} «{' '.join(words)}», {where}), новые сверху:\n" + "\n".join(fmt(shown)) + more + note)
