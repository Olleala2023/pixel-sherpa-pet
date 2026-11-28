"""Клавиша диктовки: разбор клавиш и состояния Trigger (sherpa/keyhook.py). Хук Windows не ставим."""
import pytest

from sherpa.keyhook import KeySpec, Trigger, parse, safe_parse

LALT, RALT, LCTRL, LSHIFT, TAB, ESC, D, F9 = 0xA4, 0xA5, 0xA2, 0xA0, 0x09, 0x1B, 0x44, 0x78


def make(spec="LAlt", mode="hold"):
    acts = []
    return Trigger(parse(spec), mode, acts.append), acts


def press(tr, vk, t):
    return tr.key(vk, True, t)


def release(tr, vk, t):
    return tr.key(vk, False, t)


# ---------- разбор ----------

@pytest.mark.parametrize("text, back, human", [
    ("LAlt", "LAlt", "Левый Alt"),
    ("ralt", "RAlt", "Правый Alt"),
    ("Alt+Ctrl+d", "Ctrl+Alt+D", "Ctrl+Alt+D"),
    ("F9", "F9", "F9"),
    ("Win+Space", "Win+Space", "Win+Space"),
    ("Ctrl+VKC0", "Ctrl+VKC0", "Ctrl+VKC0"),
])
def test_parse_roundtrip(text, back, human):
    s = parse(text)
    assert str(s) == back and s.human() == human and parse(str(s)) == s


@pytest.mark.parametrize("text", ["", "D", "Space", "Shift+A", "Ctrl+", "Hyper+D", "Ctrl+LAlt", "Ctrl+Что"])
def test_parse_refuses(text):
    with pytest.raises(ValueError):
        parse(text)


def test_safe_parse_falls_back():
    assert str(safe_parse("ерунда")) == "LAlt" and str(safe_parse(None)) == "LAlt"


# ---------- одиночный Alt, «зажми и говори» ----------

def test_hold_alt_records_and_masks_release():
    tr, acts = make()
    assert press(tr, LALT, 0.0) == "pass"  # нажатие доходит до программы
    assert press(tr, LALT, 0.5) == "pass"  # автоповтор
    assert release(tr, LALT, 2.0) == "mask"  # отпускание подменяем — меню окна не откроется
    assert acts == ["start", "finish"] and tr.state == "idle"


def test_foreign_mask_key_is_ignored():
    """Hex сам подменяет отпускание Alt клавишей 0xE8 — это не «другая клавиша», запись не отменяется."""
    tr, acts = make()
    press(tr, LALT, 0.0)
    assert press(tr, 0xE8, 2.0) == "pass" and release(tr, 0xE8, 2.0) == "pass"
    release(tr, LALT, 2.0)
    assert acts == ["start", "finish"]


def test_short_tap_is_plain_alt():
    tr, acts = make()
    press(tr, LALT, 0.0)
    assert release(tr, LALT, 0.1) == "pass"  # касание: меню по Alt работает как раньше
    assert acts == ["start", "cancel"]


def test_alt_tab_cancels_and_passes():
    tr, acts = make()
    press(tr, LALT, 0.0)
    assert press(tr, TAB, 0.4) == "pass"
    release(tr, TAB, 0.5)
    assert press(tr, TAB, 0.6) == "pass"
    release(tr, TAB, 0.7)
    assert release(tr, LALT, 1.0) == "pass"  # Alt+Tab должен закончиться настоящим отпусканием
    assert acts == ["start", "chord"]
    press(tr, LALT, 2.0)  # потом — снова диктовка
    assert acts[-1] == "start"


def test_alt_after_other_key_does_not_start():
    tr, acts = make()
    press(tr, LCTRL, 0.0)
    press(tr, LALT, 0.1)  # Ctrl+Alt+… — не диктовка
    release(tr, LCTRL, 0.2)
    release(tr, LALT, 1.0)
    assert acts == []


def test_right_alt_is_other_key():
    tr, acts = make()
    press(tr, RALT, 0.0)
    release(tr, RALT, 1.0)
    assert acts == []


def test_abort_waits_for_release():
    tr, acts = make()
    press(tr, LALT, 0.0)
    tr.abort()  # 60 с вышли — запись кончилась сама
    press(tr, LALT, 0.5)  # автоповтор — новой записи нет
    assert release(tr, LALT, 61.0) == "mask" and acts == ["start"]
    press(tr, LALT, 62.0)
    assert acts == ["start", "start"]


def test_release_lost():
    tr, acts = make()
    press(tr, LALT, 0.0)
    tr.release_lost(3.0)
    assert acts == ["start", "finish"] and tr.state == "idle"


def test_revision_counts_user_keys():
    tr, _ = make()
    r = tr.revision
    press(tr, D, 0.0)
    release(tr, D, 0.1)
    press(tr, D, 0.2)
    assert tr.revision == r + 2


def test_disabled_passes_everything():
    tr, acts = make()
    tr.enabled = False
    press(tr, LALT, 0.0)
    assert release(tr, LALT, 2.0) == "pass" and acts == []


# ---------- «нажал — говоришь — нажал» ----------

def test_toggle_alt():
    tr, acts = make(mode="toggle")
    press(tr, LALT, 0.0)
    assert release(tr, LALT, 0.1) == "mask" and tr.state == "locked"
    press(tr, D, 1.0)  # печатать во время записи можно
    release(tr, D, 1.1)
    press(tr, LALT, 5.0)
    assert release(tr, LALT, 5.1) == "mask"
    assert acts == ["start", "finish"] and tr.state == "idle"


def test_toggle_escape_cancels():
    tr, acts = make(mode="toggle")
    press(tr, LALT, 0.0)
    release(tr, LALT, 0.1)
    assert press(tr, ESC, 2.0) == "swallow"
    assert acts == ["start", "cancel"]


def test_long_toggle_needs_second_escape():
    tr, acts = make(mode="toggle")
    press(tr, LALT, 0.0)
    release(tr, LALT, 0.1)
    assert press(tr, ESC, 15.0) == "swallow"
    release(tr, ESC, 15.1)
    assert acts == ["start", "confirm"] and tr.state == "locked"  # запись идёт дальше
    press(tr, ESC, 20.0)  # через 5 с — снова только предупреждение
    release(tr, ESC, 20.1)
    press(tr, ESC, 21.0)  # второй за 3 с — отмена
    assert acts == ["start", "confirm", "confirm", "cancel"] and tr.state == "idle"


def test_long_toggle_without_confirm():
    tr, acts = make(mode="toggle")
    tr.confirm_long_s = None
    press(tr, LALT, 0.0)
    release(tr, LALT, 0.1)
    press(tr, ESC, 15.0)
    assert acts == ["start", "cancel"]


def test_hold_escape_is_cancel_not_chord():
    tr, acts = make()
    press(tr, LALT, 0.0)
    press(tr, ESC, 5.0)
    assert acts == ["start", "cancel"]


def test_hold_through_keys():
    tr, acts = make()
    tr.hold_through = True
    press(tr, LALT, 0.0)
    assert press(tr, TAB, 0.5) == "pass" and acts == ["start", "chord"]  # раньше секунды — сочетание
    release(tr, TAB, 0.6)
    release(tr, LALT, 0.7)
    press(tr, LALT, 2.0)
    assert press(tr, D, 3.5) == "pass"  # держат больше секунды — клавиша работает, запись идёт
    release(tr, D, 3.6)
    release(tr, LALT, 5.0)
    assert acts == ["start", "chord", "start", "finish"]


def test_escape_cancels_pending_enter():
    tr, acts = make()
    tr.esc_block_until = 10.0
    r = tr.revision
    assert press(tr, ESC, 9.0) == "swallow" and tr.revision == r + 1
    release(tr, ESC, 9.1)
    assert press(tr, ESC, 9.5) == "pass"  # второй раз — обычный Esc


# ---------- сочетание ----------

def test_combo_hold_swallows_key_and_masks_alt():
    tr, acts = make("Ctrl+Alt+D")
    press(tr, LCTRL, 0.0)
    press(tr, LALT, 0.0)
    assert press(tr, D, 0.1) == "swallow"
    assert press(tr, D, 0.6) == "swallow"  # автоповтор
    assert release(tr, D, 2.0) == "swallow"
    assert release(tr, LCTRL, 2.1) == "pass"
    assert release(tr, LALT, 2.1) == "mask"
    assert acts == ["start", "finish"]


def test_combo_needs_exact_mods():
    tr, acts = make("Ctrl+Alt+D")
    press(tr, LCTRL, 0.0)
    assert press(tr, D, 0.1) == "pass" and acts == []


def test_bare_function_key():
    tr, acts = make("F9", mode="toggle")
    assert press(tr, F9, 0.0) == "swallow"
    assert release(tr, F9, 0.1) == "swallow"
    press(tr, F9, 3.0)
    release(tr, F9, 3.1)
    assert acts == ["start", "finish"]


# ---------- назначить клавишу ----------

def capture(tr):
    got = []
    tr.capture(got.append)
    return got


def test_capture_single_modifier():
    tr, acts = make("F9")
    got = capture(tr)
    assert press(tr, RALT, 0.0) == "swallow"
    assert release(tr, RALT, 0.2) == "swallow"
    assert got == [KeySpec(frozenset(), RALT)] and acts == [] and tr.capture_cb is None


def test_capture_combo_and_escape():
    tr, _ = make()
    got = capture(tr)
    press(tr, LCTRL, 0.0)
    press(tr, LSHIFT, 0.0)
    press(tr, D, 0.1)
    assert got == [parse("Ctrl+Shift+D")]
    got = capture(tr)
    press(tr, ESC, 0.0)
    assert got == [None]


def test_capture_refuses_plain_letter():
    tr, _ = make()
    got = capture(tr)
    press(tr, D, 0.0)
    assert isinstance(got[0], str)


def test_capture_restarts_after_releasing_two_mods():
    tr, _ = make()
    got = capture(tr)
    press(tr, LCTRL, 0.0)
    press(tr, LALT, 0.0)
    release(tr, LCTRL, 0.1)
    release(tr, LALT, 0.1)
    assert got == []
    press(tr, LSHIFT, 1.0)
    release(tr, LSHIFT, 1.1)
    assert got == [KeySpec(frozenset(), LSHIFT)]
