"""Озвучка в мозге: подготовка текста, нарезка, /speak. Настоящую модель Silero тесты не грузят — подмена в fake_tts."""
import io
import sys
import wave

import numpy as np
import pytest

import brain.tts as tts_mod
from brain.config import load_config


# --- подготовка текста ---

@pytest.mark.parametrize("raw, want", [
    ("**Привет**, `мир`!", "Привет, мир!"),
    ("Смотри [сайт](https://example.com) тут", "Смотри сайт тут."),
    ("Ссылка https://example.com/a?b=1 вот", "Ссылка ссылка вот."),
    ("Встреча в 14:30.", "Встреча в четырнадцать тридцать."),
    ("В 9:05 подъём", "В девять ноль пять подъём."),
    ("Ровно в 15:00", "Ровно в пятнадцать часов."),
    ("Скидка 1%, 2% и 5%.", "Скидка один процент, два процента и пять процентов."),
    ("Всего 3,5 кг", "Всего три запятая пять кг."),
    ("Заплатил 120 рублей", "Заплатил сто двадцать рублей."),
    ("Готово 🎉✅ → да", "Готово да."),
])
def test_prepare_text(raw, want):
    assert tts_mod.prepare_text(raw) == want


def test_prepare_text_lists_and_code():
    raw = "Вот план:\n- купить хлеб\n- позвонить маме\n```python\nprint(1)\n```\nВсё."
    assert tts_mod.prepare_text(raw) == "Вот план: купить хлеб. позвонить маме. Всё."


def test_prepare_text_empty_when_nothing_to_read():
    assert tts_mod.prepare_text("🎉 ```x``` ***") == ""


def test_cut_for_speech_at_sentence_end():
    text = "Первое предложение. Второе предложение. Третье предложение."
    assert tts_mod.cut_for_speech(text, 45) == "Первое предложение. Второе предложение."
    assert tts_mod.cut_for_speech(text, 1000) == text
    assert tts_mod.cut_for_speech("слово " * 20, 30) == "слово слово слово слово слово"  # без точек — по пробелу


def test_split_chunks_respects_limit_and_keeps_text():
    text = " ".join(f"Это предложение номер {i}." for i in range(1, 30))
    chunks = tts_mod.split_chunks(text, 100)
    assert all(len(c) <= 100 for c in chunks)
    assert " ".join(chunks) == text
    long = "слово, " * 100
    assert all(len(c) <= 100 for c in tts_mod.split_chunks(long, 100))


# --- сервер ---

class _Tensor:
    def __init__(self, a):
        self.a = a

    def detach(self):
        return self

    def cpu(self):
        return self

    def numpy(self):
        return self.a


class FakeModel:
    def __init__(self):
        self.calls = []

    def to(self, _):
        return self

    def apply_tts(self, text, speaker, sample_rate, put_accent=True, put_yo=True):
        self.calls.append((text, speaker))
        if "ОШИБКА" in text:
            raise ValueError("нечитаемо")
        return _Tensor(np.full(sample_rate // 10, 0.1, dtype=np.float32))  # 0,1 с


@pytest.fixture
def fake_tts(client, monkeypatch):
    """Озвучка без torch: модель — заглушка, файл «модели» создан."""
    model = FakeModel()
    client.cfg.tts_model.parent.mkdir(parents=True, exist_ok=True)
    client.cfg.tts_model.write_bytes(b"x")
    monkeypatch.setattr(tts_mod.Tts, "_load", lambda self: setattr(self, "model", model))
    client.model = model
    return client


def wav_info(data: bytes):
    with wave.open(io.BytesIO(data), "rb") as w:
        return w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()


def test_speak_returns_wav(fake_tts):
    r = fake_tts.post("/speak", json={"text": "Привет! Как дела?"})
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/wav"
    assert wav_info(r.content)[:3] == (48000, 1, 2)
    assert "x-synth-ms" in r.headers
    assert fake_tts.model.calls == [("Привет! Как дела?", "xenia")]


def test_speak_uses_requested_speaker(fake_tts):
    assert fake_tts.post("/speak", json={"text": "Привет.", "speaker": "eugene"}).status_code == 200
    assert fake_tts.model.calls[-1][1] == "eugene"


def test_speak_bad_speaker(fake_tts):
    r = fake_tts.post("/speak", json={"text": "Привет.", "speaker": "вася"})
    assert r.status_code == 400 and r.json()["error"] == "bad_speaker"


def test_speak_cleans_text_and_cuts_long(fake_tts):
    fake_tts.cfg.tts_max_chars = 30
    fake_tts.post("/speak", json={"text": "**Первое** предложение. Второе предложение. Третье."})
    assert fake_tts.model.calls[0][0] == "Первое предложение."


def test_speak_nothing_to_read(fake_tts):
    r = fake_tts.post("/speak", json={"text": "🎉🎉"})
    assert r.status_code == 400 and r.json()["error"] == "empty_text"


def test_speak_skips_unreadable_chunk(fake_tts):
    text = "Хорошая фраза. " + "ОШИБКА " * 60 + "Ещё одна хорошая фраза."
    r = fake_tts.post("/speak", json={"text": text})
    assert r.status_code == 200
    assert wav_info(r.content)[3] > 0


def test_speak_all_chunks_fail(fake_tts):
    r = fake_tts.post("/speak", json={"text": "ОШИБКА тут."})
    assert r.status_code == 503 and r.json()["error"] == "nothing_to_say"


def test_speak_without_model_file(client):
    r = client.post("/speak", json={"text": "Привет."})
    assert r.status_code == 503 and r.json()["error"] == "no_tts_model"
    assert "download_tts" in r.json()["message"]


def test_speak_without_torch(client, monkeypatch):
    client.cfg.tts_model.parent.mkdir(parents=True, exist_ok=True)
    client.cfg.tts_model.write_bytes(b"x")
    monkeypatch.setitem(sys.modules, "torch", None)  # import torch → ImportError
    r = client.post("/speak", json={"text": "Привет."})
    assert r.status_code == 503 and r.json()["error"] == "no_torch"


def test_speak_switched_off(fake_tts):
    fake_tts.cfg.tts_enabled = False
    r = fake_tts.post("/speak", json={"text": "Привет."})
    assert r.status_code == 503 and r.json()["error"] == "tts_off"
    assert fake_tts.get("/health").json()["tts_ready"] is False


def test_health_reports_tts(fake_tts):
    h = fake_tts.get("/health").json()
    assert h["tts_ready"] is True and h["tts_loaded"] is False
    fake_tts.post("/speak", json={"text": "Привет."})
    assert fake_tts.get("/health").json()["tts_loaded"] is True


def test_warm_loads_model_in_background(fake_tts):
    import time

    assert fake_tts.get("/health").json()["tts_loaded"] is False
    assert fake_tts.post("/speak/warm").json()["ok"] is True
    for _ in range(50):  # загрузка идёт в фоне мозга
        if fake_tts.get("/health").json()["tts_loaded"]:
            break
        time.sleep(0.05)
    assert fake_tts.get("/health").json()["tts_loaded"] is True
    assert fake_tts.model.calls == []  # прогрев ничего не синтезирует
    assert fake_tts.post("/speak/warm").json()["loaded"] is True  # повторный — просто «уже готово»


def test_warm_without_model_is_silent(client):
    r = client.post("/speak/warm")
    assert r.status_code == 200 and r.json()["loaded"] is False
    assert client.post("/speak", json={"text": "Привет."}).json()["error"] == "no_tts_model"  # ошибку скажет /speak


def test_warm_switched_off(fake_tts):
    fake_tts.cfg.tts_enabled = False
    assert fake_tts.post("/speak/warm").json() == {"ok": False, "loaded": False}


def test_model_unloads_after_idle(fake_tts):
    fake_tts.post("/speak", json={"text": "Привет."})
    tts = fake_tts.brain.tts
    tts.last_used -= 10_000
    tts.maybe_unload()
    assert not tts.loaded


def test_config_reads_tts_section(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[tts]\nenabled = false\nmodel = "m/x.pt"\nspeaker = "eugene"\nthreads = 2\n'
                 'idle_unload_s = 5\nmax_chars = 100\n', encoding="utf-8")
    c = load_config(p)
    assert (c.tts_enabled, c.tts_speaker, c.tts_threads, c.tts_idle_unload_s, c.tts_max_chars) == (
        False, "eugene", 2, 5.0, 100)
    assert c.tts_model.parts[-2:] == ("m", "x.pt")


def test_wav_roundtrip():
    wav = tts_mod.to_wav(np.array([0, 1000, -1000], dtype=np.int16))
    assert wav_info(wav) == (48000, 1, 2, 3)
