# -*- coding: utf-8 -*-
"""Обработка продиктованного текста перед вставкой. Только правила, без нейронки.

Порядок (как в Hex, src/dictation/processor.rs, но правила свои — у Hex их для русского нет):
1. слова-паразиты (fillers.py), если включено;
2. команды голосом: «новая строка», «новый абзац», «открыть/закрыть кавычки», «открыть/закрыть скобку»;
3. знаки голосом: «запятая», «двоеточие», «вопросительный знак», «решётка», «нижнее подчёркивание»,
   «слэш», «смайлик», почта «иван собака mail точка ру» → «иван@mail.ru»;
4. словарь замен пользователя: «шерпа = Шерпа»;
5. стиль чата (только в программах из списка): без точки в конце, с маленькой буквы.

Слова, у которых есть обычный смысл, сами по себе не трогаем: «точка зрения», «собака лает»,
«первый абзац» остаются как есть.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import fillers

_W = r"[^\W\d_]"
_B = rf"(?<!{_W})"  # начало слова
_E = rf"(?!{_W})"  # конец слова


def _cmd(words: str, before: str = ",", after: str = ",") -> re.Pattern:
    """Знаки вокруг команды ставит сама модель речи («привет, новая строка. Как…») — они лишние.
    Точка перед «новой строкой» — конец прошлого предложения, её оставляем; перед «закрыть кавычки»
    убираем (точка встанет после кавычки), после «закрыть скобку» — оставляем."""
    return re.compile(rf"[ \t]*[{before}]?[ \t]*{_B}(?:{words}){_E}[ \t]*[{after}]?[ \t]*", re.I)


NEWLINE = _cmd(r"нов(?:ая|ую) строк[аиу]|с новой строки|перенос строки", after=",.;:")
PARAGRAPH = _cmd(r"нов(?:ый|ого) абзац|с нового абзаца", after=",.;:")
Q_OPEN = _cmd(r"(?:открыть|открой|открываем) кавычк[иу]|кавычки открываются|открывающ(?:ая|ие|ую) кавычк[аиу]",
              after=",.")
Q_CLOSE = _cmd(r"(?:закрыть|закрой|закрываем) кавычк[иу]|кавычки закрываются|закрывающ(?:ая|ие|ую) кавычк[аиу]",
               before=",.")
B_OPEN = _cmd(r"(?:открыть|открой|открываем) скобк[уи]|скобка открывается|открывающая скобка", after=",.")
B_CLOSE = _cmd(r"(?:закрыть|закрой|закрываем) скобк[уи]|скобка закрывается|закрывающая скобка", before=",.")


def spoken_format(text: str) -> str:
    s = PARAGRAPH.sub("\n\n", text)
    s = NEWLINE.sub("\n", s)
    s = Q_OPEN.sub(" «", s)
    s = Q_CLOSE.sub("» ", s)
    s = B_OPEN.sub(" (", s)
    s = B_CLOSE.sub(") ", s)
    s = re.sub(r"[ \t]+([»)])", r"\1", s)
    s = re.sub(r"([«(])[ \t]+", r"\1", s)
    s = re.sub(r"[ \t]+([,.!?;:…])", r"\1", s)
    s = re.sub(r"[ \t]*\n[ \t]*", "\n", s)
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r"(^|\n)[ \t]+", r"\1", s)
    if s is not text and s != text:  # после переноса строки — с заглавной, как начало предложения
        s = re.sub(r"(\n)([«(]?)(\w)", lambda m: m.group(1) + m.group(2) + m.group(3).upper(), s)
    return s.rstrip(" \t")


# --- знаки голосом: (слова, знак, как приклеивать) ---
# left — к слову слева («привет,»); right — к слову справа («#работа»); join — с обеих сторон («a_b»);
# spaced — пробелы с двух сторон (« — »)
SYMBOLS = [
    (r"точка с запятой", ";", "left"),
    (r"восклицательный знак", "!", "left"),
    (r"вопросительный знак", "?", "left"),
    (r"запятая", ",", "left"),
    (r"двоеточие", ":", "left"),
    (r"многоточие", "…", "left"),
    (r"грустный смайли?к", ":(", "spaced"),
    (r"смайли?к", ":)", "spaced"),
    (r"решётка|решетка|хэштег|хештег", "#", "right"),
    (r"знак собаки|собачка", "@", "join"),
    (r"нижнее подчёркивание|нижнее подчеркивание", "_", "join"),
    (r"обратный сл[еэ]ш", "\\", "join"),
    (r"сл[еэ]ш|косая черта", "/", "join"),
    (r"дефис", "-", "join"),
    (r"тире", "—", "spaced"),
    (r"знак процента", "%", "left"),
    (r"знак доллара", "$", "right"),
]
# вокруг слова-знака модель речи сама ставит свои знаки («привет, запятая. Как», «дела? Вопросительный знак?»)
_SYM = [(re.compile(rf"[ \t]*[,.?!]?[ \t]*{_B}(?:{w}){_E}[ \t]*([,.?!]?)[ \t]*", re.I), sym, kind)
        for w, sym, kind in SYMBOLS]
LOWER_NEXT = "\x01"  # метка: после вставленной запятой модель начала новое предложение — слово с маленькой

# --- почта и сайты: модель пишет их по-русски или вперемешку («иваn собака mail точка рu») ---
TRANSLIT = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                    ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r",
                     "s", "t", "u", "f", "h", "c", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya"]))
KNOWN = {"yandeks": "yandex", "meyl": "mail", "mayl": "mail", "meil": "mail", "gmeyl": "gmail", "dzhimeyl": "gmail",
         "dzhimeil": "gmail", "gugl": "google", "rambler": "rambler", "outluk": "outlook", "hotmeyl": "hotmail",
         "kom": "com", "ru": "ru", "org": "org", "io": "io", "net": "net", "com": "com", "info": "info"}
TLD = r"[рr][уu]|ком|com|орг|org|рф|ио|io|net|инфо|info"


def latin(word: str) -> str:
    """По звуку: «яндекс» → yandex, «рu» → ru; кириллический домен «рф» оставляем."""
    w = word.lower()
    if w == "рф":
        return w
    w = "".join(TRANSLIT.get(c, c) for c in w)
    return KNOWN.get(w, w)


_MAIL = re.compile(rf"{_B}([\w.\-]+)[ \t,]+собака[ \t,]+([\w\-]+(?:[ \t]+точка[ \t]+[\w\-]+)*)[ \t,]+точка[ \t]+"
                   rf"({TLD}){_E}", re.I)
_DOT_DOMAIN = re.compile(rf"{_B}([\w\-]+)[ \t]+точка[ \t]+({TLD}){_E}", re.I)


def _mail(m: re.Match) -> str:
    host = ".".join(latin(h) for h in re.split(r"[ \t]+точка[ \t]+", m.group(2)))
    return f"{latin(m.group(1))}@{host}.{latin(m.group(3))}"


def _symbol(m: re.Match, sym: str, kind: str) -> str:
    rep = {"left": sym + " ", "right": " " + sym, "join": sym, "spaced": " " + sym + " "}[kind]
    if sym in ",;:" and m.group(1) == ".":
        rep += LOWER_NEXT
    return rep


def spoken_symbols(text: str) -> str:
    s = _MAIL.sub(_mail, text)
    s = _DOT_DOMAIN.sub(lambda m: f"{latin(m.group(1))}.{latin(m.group(2))}", s)
    for rx, sym, kind in _SYM:
        s = rx.sub(lambda m, sym=sym, kind=kind: _symbol(m, sym, kind), s)
    s = re.sub(rf"{LOWER_NEXT}([ \t]*)(\w)", lambda m: m.group(1) + m.group(2).lower(), s).replace(LOWER_NEXT, "")
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r"([,;:])\1+", r"\1", s)
    s = re.sub(r"[ \t]+([,;!?…]|:(?![()]))", r"\1", s)
    s = re.sub(r"([!?…])[ \t]+(\w)", lambda m: m.group(1) + " " + m.group(2).upper(), s)
    s = re.sub(r"[ \t]*\n[ \t]*", "\n", s)
    s = re.sub(r"(^|\n)[ \t]+", r"\1", s)
    return s.rstrip(" \t")


# --- словарь замен ---
def parse_words(text: str) -> list[tuple[str, str]]:
    """Строки «что = на что» (или «→», «->»). Пустые и с # в начале — пропускаем."""
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = re.split(r"\s*(?:=|→|->)\s*", line, maxsplit=1)
        if len(parts) == 2 and parts[0].strip():
            out.append((parts[0].strip(), parts[1].strip()))
    return out[:300]


def replace_words(text: str, rules: list[tuple[str, str]]) -> str:
    for src, dst in sorted(rules, key=lambda r: len(r[0]), reverse=True):  # длинные фразы раньше коротких
        words = r"[ \t]+".join(re.escape(w) for w in src.split())
        rx = re.compile(rf"(?<![\w]){words}(?![\w])", re.I)

        def sub(m: re.Match, dst=dst) -> str:
            at_start = m.start() == 0 or re.search(r"[.!?…\n][ \t]*$", m.string[: m.start()])
            if at_start and m.group(0)[:1].isupper() and dst[:1].islower():
                return dst[:1].upper() + dst[1:]
            return dst

        text = rx.sub(sub, text)
    return text


# --- стиль чата ---
def chat_style(text: str, no_period: bool, lower: bool) -> str:
    s = text
    if no_period and not re.search(r"(\.\.\.|…)\s*$", s):
        s = re.sub(r"[.,;:]+([ \t]*)$", r"\1", s)
    first = re.match(r"\w+", s)
    if lower and first and s[0].isupper() and not any(c.isupper() for c in first.group(0)[1:]):
        s = s[0].lower() + s[1:]  # «GigaAM», «США» не трогаем
    return s


def app_matches(apps: str, *names: str) -> bool:
    """apps — «telegram, whatsapp»; совпадение по части имени программы или заголовка окна."""
    keys = [a.strip().lower() for a in re.split(r"[,;\n]", apps or "") if a.strip()]
    hay = " ".join(n.lower() for n in names if n)
    return any(k in hay for k in keys)


@dataclass
class Options:
    clean: bool = True
    commands: bool = True
    symbols: bool = True
    words: list = field(default_factory=list)
    chat: bool = False  # программа из списка чатов
    no_period: bool = False
    lower: bool = False


def process(text: str, o: Options) -> str:
    s = (text or "").strip()
    if o.clean:
        s = fillers.clean(s)
    if o.commands:
        s = spoken_format(s)
    if o.symbols:
        s = spoken_symbols(s)
    if o.words:
        s = replace_words(s, o.words)
    if o.chat:
        s = chat_style(s, o.no_period, o.lower)
    return s.strip(" \t") if s.strip() else ""
