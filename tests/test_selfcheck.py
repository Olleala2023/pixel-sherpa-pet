"""Проверка установки (sherpa/selfcheck.py): на временных папках, настоящий проект, pip и сеть не трогаем."""
import sys
from pathlib import Path

import pytest

from sherpa import selfcheck as sc


@pytest.fixture
def root(tmp_path, monkeypatch):
    """Папка «проекта»: requirements из установленных пакетов, модели нет, torch не найден."""
    (tmp_path / "brain").mkdir()
    (tmp_path / "requirements.txt").write_text("# комментарий\npytest\n", encoding="utf-8")
    monkeypatch.setattr(sc, "_importable", lambda name: False)
    return tmp_path


def keys(problems):
    return [p.key for p in problems]


def test_ничего_не_хватает(root, monkeypatch):
    monkeypatch.setattr(sc, "_importable", lambda name: True)
    for rel in (sc.DEFAULT_STT, sc.DEFAULT_TTS):
        f = root / "brain" / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")
    assert sc.find_problems(root) == []


def test_нет_моделей_и_пакетов_озвучки(root):
    got = sc.find_problems(root)
    assert keys(got) == ["stt", "tts"]
    tts = got[1]
    assert tts.steps == [["-m", "pip", "install", "-q", "-r", "requirements-tts.txt"], ["tools/download_tts.py"]]
    assert got[0].steps == [["tools/download_model.py"]]


def test_озвучка_докачивает_только_недостающее(root, monkeypatch):
    monkeypatch.setattr(sc, "_importable", lambda name: True)  # torch есть, модели Silero нет
    tts = next(p for p in sc.find_problems(root) if p.key == "tts")
    assert tts.steps == [["tools/download_tts.py"]]


def test_озвучка_выключена_в_меню_не_предлагается(root):
    assert "tts" not in keys(sc.find_problems(root, speak=False))


def test_озвучка_выключена_в_конфиге_не_предлагается(root):
    (root / "brain" / "config.toml").write_text("[tts]\nenabled = false\n", encoding="utf-8")
    assert "tts" not in keys(sc.find_problems(root))


def test_путь_модели_берётся_из_конфига(root):
    (root / "brain" / "config.toml").write_text('[gigaam]\nmodel = "mine/m.onnx"\n', encoding="utf-8")
    assert "stt" in keys(sc.find_problems(root))
    (root / "brain" / "mine").mkdir()
    (root / "brain" / "mine" / "m.onnx").write_bytes(b"x")
    assert "stt" not in keys(sc.find_problems(root))


def test_нет_пакета_из_requirements(root):
    (root / "requirements.txt").write_text("pytest\nnot-a-real-package-xyz==1.0\nhttpx[socks]==0.28.1\n",
                                           encoding="utf-8")
    got = sc.find_problems(root)
    pk = got[0]
    assert pk.key == "packages" and pk.needs_restart
    assert "not-a-real-package-xyz" in pk.title and "pytest" not in pk.title
    assert pk.steps == [["-m", "pip", "install", "-q", "-r", "requirements.txt"]]


def test_extras_и_версии_в_requirements_разбираются(tmp_path):
    req = tmp_path / "requirements.txt"
    req.write_text("numpy==2.4.4\npydantic-ai-slim[openrouter,web-fetch]==2.68.0  # хвост\n\n# - пусто\n",
                   encoding="utf-8")
    assert sc._package_names(req) == ["numpy", "pydantic-ai-slim"]


def test_describe_называет_находки(root):
    text, hint = sc.describe(sc.find_problems(root))
    assert "модель распознавания речи" in text and "озвучка ответов" in text
    assert hint


def test_run_steps_выполняет_шаги_и_сообщает_о_перезапуске(root, monkeypatch):
    monkeypatch.setattr(sc, "python_exe", lambda: Path(sys.executable))
    seen = []
    ok = sc.Problem("a", "первое", "", [["-c", "open('a.txt','w').write('1')"]])
    pk = sc.Problem("packages", "пакеты", "", [["-c", "open('b.txt','w').write('2')"]], needs_restart=True)
    assert sc.run_steps([ok, pk], root, on_step=lambda p: seen.append(p.key)) is True
    assert seen == ["a", "packages"]
    assert (root / "a.txt").exists() and (root / "b.txt").exists()
    assert sc.run_steps([ok], root) is False


def test_run_steps_сбой_с_понятным_текстом(root, monkeypatch):
    monkeypatch.setattr(sc, "python_exe", lambda: Path(sys.executable))
    bad = sc.Problem("tts", "озвучка ответов", "", [["-c", "import sys; sys.exit('нет сети')"]])
    after = sc.Problem("stt", "модель", "", [["-c", "open('never.txt','w')"]])
    with pytest.raises(sc.SelfCheckError, match="озвучка ответов: нет сети"):
        sc.run_steps([bad, after], root)
    assert not (root / "never.txt").exists()  # после сбоя дальше не идём


def test_один_и_тот_же_набор_предлагается_один_раз(root):
    p = sc.find_problems(root)
    assert not sc.already_shown(p, root)
    sc.mark_shown(p, root)
    assert sc.already_shown(p, root)
    assert sc.already_shown(list(reversed(p)), root)  # порядок не важен
    assert not sc.already_shown(p[:1], root)  # набор изменился — снова можно
