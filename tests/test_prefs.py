"""Память пса между запусками (sherpa/prefs.py)."""
import json

import pytest

from sherpa import prefs


def test_defaults_without_file(tmp_path):
    got = prefs.load(tmp_path / "нет.json")
    assert {k: got[k] for k in ("scale", "roaming", "sound", "bubble")} == \
        {"scale": 3, "roaming": True, "sound": True, "bubble": True}
    assert got["dictation"] and got["dictation_key"] == "LAlt" and got["dictation_mode"] == "hold"
    assert got["dictation_clean"] and got["dictation_rescue"] and not got["dictation_chat_enter"]
    assert got == prefs.DEFAULTS


def test_roundtrip(tmp_path):
    p = tmp_path / "s.json"
    mine = {"scale": 5, "roaming": False, "sound": False, "bubble": False, "dictation": False,
            "dictation_key": "Ctrl+Alt+D", "dictation_mode": "toggle", "dictation_clean": False,
            "dictation_commands": False, "dictation_symbols": False, "dictation_words": "шерпа = Шерпа",
            "dictation_rescue": False, "dictation_hold_through": True, "dictation_chat_apps": "whatsapp",
            "dictation_chat_enter": True, "dictation_chat_noperiod": True, "dictation_chat_lower": True,
            "speak": False, "speak_voice": "eugene"}
    assert set(mine) == set(prefs.DEFAULTS)
    prefs.save({**mine, "лишнее": 1}, p)
    assert prefs.load(p) == mine
    assert "лишнее" not in json.loads(p.read_text(encoding="utf-8"))


@pytest.mark.parametrize("text", ["{битый", "[]", '"строка"', ""])
def test_broken_file_gives_defaults(tmp_path, text):
    p = tmp_path / "s.json"
    p.write_text(text, encoding="utf-8")
    assert prefs.load(p) == prefs.DEFAULTS


def test_bad_values_are_dropped(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"scale": 9, "roaming": "да", "sound": False, "bubble": None, "dictation": 1,
                             "dictation_key": 5, "dictation_mode": "всегда"}), encoding="utf-8")
    assert prefs.load(p) == {**prefs.DEFAULTS, "sound": False}


def test_speech_prefs(tmp_path):
    p = tmp_path / "s.json"
    assert prefs.load(p)["speak"] is True and prefs.load(p)["speak_voice"] == "xenia"
    p.write_text(json.dumps({"speak": False, "speak_voice": "eugene"}), encoding="utf-8")
    assert (prefs.load(p)["speak"], prefs.load(p)["speak_voice"]) == (False, "eugene")
    p.write_text(json.dumps({"speak": "нет", "speak_voice": "вася"}), encoding="utf-8")
    assert (prefs.load(p)["speak"], prefs.load(p)["speak_voice"]) == (True, "xenia")


def test_save_to_readonly_place_does_not_crash(tmp_path):
    prefs.save({"scale": 4}, tmp_path / "нет-папки" / "s.json")  # просто не сохранилось


def test_update_does_not_touch_settings():
    from sherpa import updater

    assert "sherpa-settings.json" in updater.PROTECTED
