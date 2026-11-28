"""Обработка диктовки перед вставкой: sherpa/postprocess.py."""
import pytest

from sherpa import postprocess as pp


@pytest.mark.parametrize("raw, want", [
    ("Привет. Новая строка. Как дела?", "Привет.\nКак дела?"),
    ("Привет, новая строка, как дела?", "Привет\nКак дела?"),
    ("Первый пункт. Новый абзац. Второй пункт.", "Первый пункт.\n\nВторой пункт."),
    ("Он сказал открыть кавычки привет закрыть кавычки и ушёл.", "Он сказал «привет» и ушёл."),
    ("Он сказал, открой кавычки, привет, закрой кавычки, и ушёл.", "Он сказал «привет» и ушёл."),
    ("Это важно открыть скобку очень закрыть скобку.", "Это важно (очень)."),
    ("Список с новой строки молоко с новой строки хлеб", "Список\nМолоко\nХлеб"),
    ("Новая строка Пиши дальше", "\nПиши дальше"),
    ("Итак Открыть кавычки. Готово, закрыть кавычки.", "Итак «Готово»."),
])
def test_spoken_format(raw, want):
    assert pp.spoken_format(raw) == want


@pytest.mark.parametrize("text", [
    "Это новая строчка в отчёте.",  # «строчка», не «строка»
    "Первый абзац получился длинным.",
    "Кавычки тут не нужны.",
])
def test_format_leaves_plain_words(text):
    assert pp.spoken_format(text) == text


@pytest.mark.parametrize("raw, want", [
    ("Привет запятая как дела вопросительный знак", "Привет, как дела?"),
    ("Привет, запятая, как дела.", "Привет, как дела."),
    ("Ура восклицательный знак получилось", "Ура! Получилось"),
    ("Итак двоеточие всё готово", "Итак: всё готово"),
    ("Пиши на иван собака mail точка ру", "Пиши на ivan@mail.ru"),  # почта — латиницей
    ("Пиши на ivan собака yandex точка ru.", "Пиши на ivan@yandex.ru."),
    ("Сайт sherpa точка ком", "Сайт sherpa.com"),
    ("Тег решётка работа", "Тег #работа"),
    ("Файл my нижнее подчёркивание file", "Файл my_file"),
    ("Путь docs слэш readme", "Путь docs/readme"),
    ("Москва тире столица", "Москва — столица"),
    ("Спасибо смайлик", "Спасибо :)"),
    # так пишет GigaAM на самом деле (озвучка голосом Windows, 28.11)
    ("Ширпа, привет, запятая. Как дела? Вопросительный знак?", "Ширпа, привет, как дела?"),
    ("Пиши на почту иваn собака mail точка рu", "Пиши на почту ivan@mail.ru"),
    ("Почта петя собака яндекс точка ру.", "Почта petya@yandex.ru."),
    ("Сайт шерпа точка рф", "Сайт sherpa.рф"),
])
def test_spoken_symbols(raw, want):
    assert pp.spoken_symbols(raw) == want


@pytest.mark.parametrize("text", [
    "Собака лает на кота.",
    "С моей точки зрения это точка невозврата.",
    "Поставь здесь запятую.",
])
def test_symbols_leave_plain_words(text):
    assert pp.spoken_symbols(text) == text


def test_words():
    rules = pp.parse_words("шерпа = Шерпа\nгига ам -> GigaAM\n# комментарий\n\nбез знака\nпайтон → Python")
    assert rules == [("шерпа", "Шерпа"), ("гига ам", "GigaAM"), ("пайтон", "Python")]
    assert pp.replace_words("шерпа знает гига ам и пайтон.", rules) == "Шерпа знает GigaAM и Python."
    assert pp.replace_words("Шерпа-пёс, шерпами", rules) == "Шерпа-пёс, шерпами"  # целые слова
    assert pp.replace_words("Гига ам — модель.", [("гига ам", "gigaam")]) == "Gigaam — модель."


@pytest.mark.parametrize("raw, no_period, lower, want", [
    ("Привет, как дела.", True, False, "Привет, как дела"),
    ("Привет, как дела?", True, False, "Привет, как дела?"),
    ("Ну и ну...", True, False, "Ну и ну..."),
    ("Привет, как дела.", True, True, "привет, как дела"),
    ("GigaAM работает.", False, True, "GigaAM работает."),
])
def test_chat_style(raw, no_period, lower, want):
    assert pp.chat_style(raw, no_period, lower) == want


def test_app_matches():
    assert pp.app_matches("telegram, whatsapp", "telegram", "")
    assert pp.app_matches("telegram", "chrome", "Telegram Web — Google Chrome")
    assert not pp.app_matches("telegram", "winword", "Документ1 - Word")
    assert not pp.app_matches("", "telegram", "")


def test_process_order():
    o = pp.Options(clean=True, commands=True, symbols=True, words=[("шерпа", "Шерпа")], chat=True,
                   no_period=True, lower=False)
    raw = "Ну, шерпа, привет. Новая строка. Э, как дела вопросительный знак"
    assert pp.process(raw, o) == "Шерпа, привет.\nКак дела?"
    assert pp.process("Э.", o) == ""
