"""Проигрыватель озвучки пса (sherpa/speech.py): без Tk и без звука — клиент, воркер, плеер и таймеры подменены."""
import io
import wave

import pytest

from sherpa import speech
from sherpa.speech import Speaker, take_sentences
from sherpa.voice import BrainError

S1 = "Первое предложение пришло целиком."
S2 = "Второе предложение тоже готово."
S3 = "Третье предложение закрывает ответ."


def make_wav(seconds=0.5, sr=8000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"\x00\x00" * int(seconds * sr))
    return buf.getvalue()


class FakeClient:
    def __init__(self):
        self.calls = []
        self.warms = 0
        self.exc = None

    def speak(self, text, voice=None):
        self.calls.append((text, voice))
        if self.exc:
            raise self.exc
        return make_wav()

    def speak_warm(self):
        self.warms += 1


class ManualWorker:
    """Как _Worker, но результат отдаётся вручную: так можно проверить порядок и «синтез закончился после stop()»."""

    def __init__(self):
        self.jobs = []
        self.done = set()

    @property
    def pending(self):
        return [i for i in range(len(self.jobs)) if i not in self.done]

    def run(self, fn, on_ok, on_err):
        self.jobs.append((fn, on_ok, on_err))

    def finish(self, i=None):
        """Завершить задачу номер i, а без номера — самую раннюю незавершённую."""
        i = self.pending[0] if i is None else i
        self.done.add(i)
        fn, on_ok, on_err = self.jobs[i]
        try:
            res = fn()
        except Exception as e:  # noqa: BLE001
            on_err(e)
        else:
            on_ok(res)


class FakeTimers:
    def __init__(self):
        self.pending = {}
        self.n = 0
        self.cancelled = []

    def after(self, ms, fn):
        self.n += 1
        self.pending[self.n] = (ms, fn)
        return self.n

    def cancel(self, i):
        self.cancelled.append(i)
        self.pending.pop(i, None)

    def fire(self):
        (i, (_, fn)) = next(iter(self.pending.items()))
        del self.pending[i]
        fn()


@pytest.fixture
def sp(tmp_path):
    played, stopped, errors = [], [], []
    client, worker, timers = FakeClient(), ManualWorker(), FakeTimers()
    s = Speaker(client, worker, on_error=errors.append, play=lambda p: played.append(p), stop=lambda: stopped.append(1),
                tmp_dir=tmp_path, after=timers.after, after_cancel=timers.cancel)
    s.client_, s.worker_, s.timers, s.played, s.stopped, s.errors = client, worker, timers, played, stopped, errors
    return s


# --- нарезка потока на предложения ---

def test_take_sentences_waits_for_sentence_end():
    assert take_sentences("Первое предложение пришло") == ([], "Первое предложение пришло")
    assert take_sentences("Первое предложение пришло. Вто") == (["Первое предложение пришло."], "Вто")
    assert take_sentences("Число 3.5 не конец. Дальше") == (["Число 3.5 не конец."], "Дальше")


def test_take_sentences_glues_short_ones_and_splits_on_newline():
    assert take_sentences("Да. Конечно, помогу вам с этим. ") == (["Да. Конечно, помогу вам с этим."], "")
    assert take_sentences("- купить свежий хлеб\n- позвонить маме вечером\nхвост") == (
        ["- купить свежий хлеб", "- позвонить маме вечером"], "хвост")


# --- речь потоком ---

def test_speech_starts_with_first_sentence_before_answer_ends(sp):
    sp.begin("eugene")
    sp.feed(S1[:20])
    assert sp.worker_.jobs == []  # предложение ещё не закончилось
    sp.feed(S1[20:] + " Втор")
    assert len(sp.worker_.jobs) == 1  # первое ушло на синтез, ответ при этом ещё не дописан
    sp.worker_.finish()
    assert sp.client_.calls == [(S1, "eugene")] and len(sp.played) == 1


def test_sentences_are_synthesized_one_by_one_in_order(sp):
    sp.begin()
    sp.feed(f"{S1} {S2} {S3}")
    sp.end()
    assert len(sp.worker_.jobs) == 1  # второе не просим, пока первое не готово
    sp.worker_.finish()
    assert len(sp.worker_.jobs) == 2
    while sp.worker_.pending:
        sp.worker_.finish()
    assert [c[0] for c in sp.client_.calls] == [S1, S2, S3]


def test_next_chunk_plays_when_previous_finishes(sp):
    sp.begin()
    sp.feed(f"{S1} {S2} ")
    sp.worker_.finish()  # первое играет
    sp.worker_.finish()  # второе синтезировано, ждёт: первое ещё звучит
    assert len(sp.played) == 1
    ms, _ = next(iter(sp.timers.pending.values()))
    assert 500 <= ms <= 600  # длина куска 0,5 с + запас
    sp.timers.fire()
    assert len(sp.played) == 2
    assert not sp.played[0].exists()  # доигранный файл убран


def test_tail_without_punctuation_is_spoken_on_end(sp):
    sp.begin()
    sp.feed("Ответ без точки в конце")
    assert sp.worker_.jobs == []
    sp.end()
    assert len(sp.worker_.jobs) == 1
    sp.worker_.finish()
    assert sp.client_.calls[0][0] == "Ответ без точки в конце"


def test_end_reads_full_text_when_no_deltas_came(sp):
    sp.begin()
    sp.end(f"{S1} {S2}")
    while sp.worker_.pending:
        sp.worker_.finish()
    assert [c[0] for c in sp.client_.calls] == [S1, S2]


def test_end_does_not_repeat_what_was_fed(sp):
    sp.begin()
    sp.feed(f"{S1} {S2}")
    sp.end(f"{S1} {S2}")  # полный текст приходит в конце, но дельты уже прочитаны
    while sp.worker_.pending:
        sp.worker_.finish()
    assert [c[0] for c in sp.client_.calls] == [S1, S2]


def test_spoken_text_is_capped(sp, monkeypatch):
    monkeypatch.setattr(speech, "MAX_SPOKEN", 70)
    sp.begin()
    sp.feed(f"{S1} {S2} {S3} ")
    sp.end()
    while sp.worker_.pending:
        sp.worker_.finish()
    assert [c[0] for c in sp.client_.calls] == [S1, S2]  # третье не влезло в лимит


# --- остановка и ошибки ---

def test_stop_cancels_pending_synthesis_and_timer(sp):
    sp.begin()
    sp.feed(f"{S1} {S2} ")
    sp.worker_.finish()
    sp.stop()  # пока пёс говорил, человек начал новую запись
    assert sp.stopped and sp.timers.cancelled
    sp.worker_.finish()  # запоздавший синтез второго
    assert len(sp.played) == 1 and not sp.busy


def test_new_speech_replaces_old(sp):
    sp.speak(S1)
    sp.speak(S2)
    sp.worker_.finish(0)  # устаревший ответ пришёл позже нового запроса
    assert sp.played == []
    sp.worker_.finish(1)
    assert len(sp.played) == 1 and sp.client_.calls[-1][0] == S2


def test_stop_removes_files(sp):
    sp.speak(S1)
    sp.worker_.finish()
    path = sp.played[0]
    assert path.exists()
    sp.stop()
    assert not path.exists()


def test_error_reported_once_and_rest_dropped(sp):
    sp.client_.exc = BrainError("no_tts_model", "Нет модели озвучки")
    sp.begin()
    sp.feed(f"{S1} {S2} {S3}")
    sp.end()
    sp.worker_.finish()
    assert [e.code for e in sp.errors] == ["no_tts_model"]
    assert len(sp.worker_.jobs) == 1 and not sp.busy  # остальные предложения не пробуем


def test_stale_error_is_ignored(sp):
    sp.client_.exc = BrainError("brain_down", "Мозг не отвечает")
    sp.speak(S1)
    sp.stop()
    sp.worker_.finish()
    assert sp.errors == []


def test_play_failure_goes_to_error(tmp_path):
    errors = []
    s = Speaker(FakeClient(), ManualWorker(), on_error=errors.append,
                play=lambda p: (_ for _ in ()).throw(RuntimeError("нет звука")), stop=lambda: None, tmp_dir=tmp_path)
    s.speak(S1)
    s.worker.finish()
    assert len(errors) == 1


def test_empty_text_does_nothing(sp):
    sp.speak("   ")
    assert sp.worker_.jobs == []


# --- прогрев и клиент ---

def test_warm_asks_brain_in_background(sp):
    sp.warm()
    assert len(sp.worker_.jobs) == 1
    sp.worker_.finish()
    assert sp.client_.warms == 1


def test_client_speak_maps_old_brain_404(monkeypatch):
    from sherpa.voice import BrainClient

    c = BrainClient()
    monkeypatch.setattr(c, "ensure_running", lambda: None)

    def fake_req(*a, **k):
        raise BrainError("http", "HTTP 404")

    monkeypatch.setattr(c, "_req", fake_req)
    with pytest.raises(BrainError) as ei:
        c.speak("Привет")
    assert ei.value.code == "old_brain"
    c.speak_warm()  # старый мозг без /speak/warm — тихо
