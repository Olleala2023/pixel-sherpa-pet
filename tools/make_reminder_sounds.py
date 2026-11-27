# -*- coding: utf-8 -*-
"""
Синтез 15 звуков-кандидатов для «сработало напоминание» (сейчас там играет «бонк» от падения).
Пишет WAV в assets/sounds/reminders/ и страницу assets/sounds/прослушать-напоминания.html.
Нужен только numpy. Запуск из корня проекта: python tools/make_reminder_sounds.py
"""
import base64
import wave
from pathlib import Path

import numpy as np

SR = 22050
SOUNDS_DIR = Path(__file__).resolve().parent.parent / "assets" / "sounds"
OUT = SOUNDS_DIR / "reminders"


# ---------- кирпичики ----------

def n(name: str) -> float:
    """Частота ноты: «C5», «F#5», «Bb4»."""
    base = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}[name[0]]
    rest = name[1:]
    if rest[0] == "#":
        base += 1
        rest = rest[1:]
    elif rest[0] == "b":
        base -= 1
        rest = rest[1:]
    midi = 12 * (int(rest) + 1) + base
    return 440.0 * 2 ** ((midi - 69) / 12)


def taxis(dur):
    return np.arange(int(SR * dur)) / SR


def fade(x, attack=0.004, release=0.01):
    """Плавный вход и выход, чтобы не щёлкало."""
    x = x.copy()
    a, r = max(1, int(SR * attack)), max(1, int(SR * release))
    x[:a] *= np.linspace(0, 1, a)
    x[-r:] *= np.linspace(1, 0, r)
    return x


def tone(f, dur, partials=((1, 1.0),), tau=0.25, attack=0.004, hard=0.0):
    """Тон с обертонами и экспоненциальным спадом. Обертоны гаснут быстрее основного (как у реальных струн/пластин)."""
    t = taxis(dur)
    y = np.zeros_like(t)
    for i, (ratio, amp) in enumerate(partials):
        y += amp * np.sin(2 * np.pi * f * ratio * t) * np.exp(-t / (tau / (1 + 0.6 * i)))
    return fade(y, attack=attack)


def bell(f, dur, tau=0.4):
    """Колокольчик: негармонические обертоны + лёгкая расстройка основного (даёт «живое» мерцание)."""
    t = taxis(dur)
    parts = [(1.0, 1.0), (1.003, 0.6), (2.0, 0.45), (2.76, 0.35), (5.4, 0.15), (8.9, 0.06)]
    y = np.zeros_like(t)
    for i, (r, a) in enumerate(parts):
        y += a * np.sin(2 * np.pi * f * r * t) * np.exp(-t / (tau / (1 + 0.5 * i)))
    return fade(y, attack=0.002, release=0.02)


def pulse(f, dur, duty=0.25, tau=None, attack=0.003):
    """Прямоугольная волна (8-бит). tau — спад, None = ровная."""
    t = taxis(dur)
    y = ((f * t) % 1.0 < duty).astype(float) * 2 - 1
    if tau:
        y *= np.exp(-t / tau)
    return fade(y * 0.6, attack=attack, release=0.012)


def sweep(f0, f1, dur, curve=1.0, shape="sine"):
    t = taxis(dur)
    freq = f0 + (f1 - f0) * (t / dur) ** curve
    ph = 2 * np.pi * np.cumsum(freq) / SR
    if shape == "square":
        return np.sign(np.sin(ph)) * 0.6
    if shape == "saw":
        return 2 * ((ph / (2 * np.pi)) % 1.0) - 1
    return np.sin(ph)


def noise(dur, seed=7):
    return np.random.default_rng(seed).uniform(-1, 1, int(SR * dur))


def place(*events):
    """events: (время_старта, массив, громкость=1)."""
    total = max(int(SR * t) + len(x) for t, x, *_ in events)
    y = np.zeros(total)
    for ev in events:
        t, x = ev[0], ev[1]
        g = ev[2] if len(ev) > 2 else 1.0
        i = int(SR * t)
        y[i:i + len(x)] += x * g
    return y


def melody(notes, step, make, tail=0.0):
    """Ноты по очереди через равные промежутки: make(f, длительность) -> массив."""
    evs = []
    for i, name in enumerate(notes):
        dur = step * 3 if i < len(notes) - 1 else step * 3 + tail
        evs.append((i * step, make(n(name), dur)))
    return place(*evs)


# ---------- 15 звуков ----------

def s01_bell():
    return place((0.0, bell(n("E6"), 1.0, 0.35)), (0.45, bell(n("E6"), 1.0, 0.35), 0.85))


def s02_doorbell():
    return place((0.0, bell(n("G5"), 0.9, 0.45)), (0.5, bell(n("E5"), 1.6, 0.7)))


def s03_musicbox():
    mb = lambda f, d: tone(f, d, ((1, 1.0), (2, 0.22), (3.01, 0.06)), tau=0.28, attack=0.002)
    return melody(["C6", "E6", "G6", "C7", "G6", "E6", "C7"], 0.13, mb, tail=0.3)


def s04_marimba():
    mr = lambda f, d: tone(f, d, ((1, 1.0), (4.0, 0.35), (9.2, 0.08)), tau=0.17, attack=0.002)
    return melody(["C5", "E5", "G5", "E5", "G5"], 0.17, mr, tail=0.2)


def s05_chip_fanfare():
    ev = [(i * 0.085, pulse(n(f), 0.2, 0.25, tau=0.16)) for i, f in enumerate(["C5", "E5", "G5", "C6"])]
    ev.append((0.34, pulse(n("E6"), 0.5, 0.25, tau=0.25)))
    return place(*ev)


def s06_ladder():
    soft = lambda f, d: tone(f, d, ((1, 1.0), (2, 0.18)), tau=0.35, attack=0.02)
    return melody(["D5", "F#5", "A5", "D6"], 0.17, soft, tail=0.5)


def s07_drops():
    def drop(f0, f1):
        d = 0.11
        return sweep(f0, f1, d, 0.35) * np.exp(-taxis(d) / 0.03)
    ev = [(0.0, drop(420, 1050)), (0.25, drop(300, 800), 0.8), (0.52, drop(520, 1300), 0.7)]
    return place(*ev)


def s08_ping_pair():
    pp = lambda f, d: tone(f, d, ((1, 1.0), (2, 0.3)), tau=0.14, attack=0.003)
    pair = [(0.0, pp(n("G5"), 0.3)), (0.11, pp(n("D6"), 0.5))]
    return place(*pair, *[(t + 0.75, x, 0.7) for t, x in pair])


def s09_sonar():
    ping = tone(1200, 0.9, ((1, 1.0), (2, 0.08)), tau=0.3, attack=0.01)
    return place((0.0, ping), (0.75, ping, 0.4), (1.4, ping, 0.15))


def s10_bowl():
    f = 220.0
    parts = ((1, 1.0), (1.004, 0.9), (2.71, 0.5), (2.72, 0.4), (4.95, 0.25), (7.5, 0.1))
    return tone(f, 2.6, parts, tau=1.5, attack=0.04)


def s11_clock():
    def beep(f=1760, d=0.07):
        return fade(np.sin(2 * np.pi * f * taxis(d)) + 0.25 * np.sin(2 * np.pi * 3 * f * taxis(d)), 0.004, 0.006)
    group = [(i * 0.12, beep()) for i in range(4)]
    return place(*group, *[(t + 0.75, x) for t, x in group])


def s12_bird():
    def chirp(f0, f1, d):
        t = taxis(d)
        ph = 2 * np.pi * np.cumsum(f0 + (f1 - f0) * np.sin(np.pi * t / d / 2)) / SR
        return fade(np.sin(ph) * np.sin(np.pi * t / d) ** 0.6, 0.005, 0.01)
    return place((0.0, chirp(2600, 3700, 0.09)), (0.14, chirp(2900, 4000, 0.09), 0.9),
                 (0.28, chirp(3900, 2800, 0.16), 0.8), (0.62, chirp(2600, 3700, 0.09), 0.7),
                 (0.76, chirp(3900, 2700, 0.18), 0.6))


def s13_woof():
    def bark(f0, f1, d=0.13):
        y = sweep(f0, f1, d, 0.6, "saw") * 0.5 + sweep(f0 * 2, f1 * 2, d, 0.6) * 0.3
        y *= np.exp(-taxis(d) / 0.07)
        y += 0.15 * noise(d) * np.exp(-taxis(d) / 0.02)
        return fade(y, 0.003, 0.02)
    return place((0.0, bark(520, 330)), (0.22, bark(560, 340), 0.9), (0.62, bark(640, 420, 0.1), 0.7))


def s14_levelup():
    notes = ["C5", "G5", "C6", "E6", "G6"]
    run = [(i * 0.07, tone(n(f), 0.2, ((1, 1.0), (2, 0.2)), tau=0.1, attack=0.002)) for i, f in enumerate(notes)]
    chord = [(0.4, bell(n(f), 0.9, 0.3), 0.6) for f in ("C6", "E6", "G6")]
    return place(*run, *chord)


def s15_pips():
    pip = lambda d: fade(np.sin(2 * np.pi * 1000 * taxis(d)), 0.004, 0.006)
    ev = [(i * 0.3, pip(0.1)) for i in range(4)]
    ev.append((1.2, pip(0.5)))
    return place(*ev)


# (файл, функция, группа, описание, громкость, ★)
SOUNDS = [
    ("01_kolokolchik.wav", s01_bell, "Колокольчики", "Колокольчик «динь-динь»: чистый, высокий, без резкости", 1.0, False),
    ("02_dvernoj_zvonok.wav", s02_doorbell, "Колокольчики", "Дверной звонок «динь-дон»: тёплый, домашний", 1.0, False),
    ("03_muzykalnaya_shkatulka.wav", s03_musicbox, "Мелодии", "Музыкальная шкатулка: мелодия вверх и обратно, нежно", 1.0, True),
    ("04_marimba.wav", s04_marimba, "Мелодии", "Маримба: деревянные тёплые ноты, как у многих телефонов", 1.0, True),
    ("05_8bit_fanfara.wav", s05_chip_fanfare, "Мелодии", "8-бит фанфара: в тон пиксельному псу", 0.8, True),
    ("06_myagkaya_lesenka.wav", s06_ladder, "Мелодии", "Мягкая лесенка вверх: спокойный «пора»", 1.0, False),
    ("07_kapli.wav", s07_drops, "Природа и мягкие", "Три капли «плюп-плюп-плюп»: самое ненавязчивое", 1.0, False),
    ("08_dvuhnotnyj_ping.wav", s08_ping_pair, "Природа и мягкие", "Двухнотный «пинг-понг» как у мессенджеров, дважды", 1.0, True),
    ("09_sonar.wav", s09_sonar, "Природа и мягкие", "Сонар: пинг и два затухающих эха", 0.8, False),
    ("10_chasha.wav", s10_bowl, "Природа и мягкие", "Поющая чаша: низкий долгий гул, медитативный", 1.0, False),
    ("11_budilnik.wav", s11_clock, "Настойчивые", "Будильник «би-би-би-би» дважды: настоящий, но не пронзительный", 0.8, False),
    ("12_ptica.wav", s12_bird, "Настойчивые", "Птичий щебет: бодрый, не раздражает", 0.8, False),
    ("13_tyav.wav", s13_woof, "Настойчивые", "«Тяв-тяв-тяв»: пёс сам напоминает о деле", 1.0, True),
    ("14_level_up.wav", s14_levelup, "Настойчивые", "«Новый уровень»: бодрый взлёт и звонкий аккорд", 1.0, False),
    ("15_signal_vremeni.wav", s15_pips, "Настойчивые", "Сигнал точного времени: четыре писка и длинный", 0.8, False),
]


TARGET_RMS_DB = -21.0   # как у «бонка» пса (−20 дБ): все кандидаты на слух одной громкости
PEAK_MAX = 0.6          # запас от перегруза


def save(name, x, gain):
    """gain — поправка к общей громкости (1.0 = ровно TARGET_RMS_DB)."""
    rms = np.sqrt(np.mean(x ** 2)) or 1
    x = x / rms * 10 ** (TARGET_RMS_DB / 20) * gain
    x = x / max(1.0, np.max(np.abs(x)) / PEAK_MAX)
    pcm = (x * 32767).astype(np.int16)
    OUT.mkdir(parents=True, exist_ok=True)
    with wave.open(str(OUT / name), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def write_page():
    """Звук встраивается в страницу (data:URI): окно просмотра может не открыть соседние файлы."""
    rows, group = [], None
    for i, (name, _, g, desc, _, star) in enumerate(SOUNDS, 1):
        if g != group:
            rows.append(f'<tr><th colspan="3">{g}</th></tr>')
            group = g
        b64 = base64.b64encode((OUT / name).read_bytes()).decode("ascii")
        mark = " ★" if star else ""
        rows.append(
            f'<tr><td class="num">{i}</td><td><b>{desc.split(":")[0]}{mark}</b><br>'
            f'<span>{desc.split(": ", 1)[1] if ": " in desc else ""}</span></td>'
            f'<td><audio controls preload="auto" src="data:audio/wav;base64,{b64}"></audio></td></tr>'
        )
    html = f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><title>Звуки напоминания Шерпы</title>
<style>
body{{font:16px system-ui,sans-serif;margin:24px;background:#f6f9fc;color:#1c2836}}
table{{border-collapse:collapse}} td{{padding:10px 14px;border-bottom:1px solid #dce6ef;vertical-align:middle}}
td.num{{color:#3298d4;font-weight:700;font-size:22px;width:36px}}
td span{{color:#5b6b7b;font-size:14px}}
th{{text-align:left;padding:22px 14px 8px;font-size:18px}}
</style></head><body>
<h1>Звук «сработало напоминание»: 15 вариантов</h1>
<p>Послушай и назови номера. ★ — мои фавориты. Громкость уже как у «бонка» пса.</p>
<table>{''.join(rows)}</table>
</body></html>"""
    (SOUNDS_DIR / "прослушать-напоминания.html").write_text(html, encoding="utf-8")


if __name__ == "__main__":
    for name, fn, _, _, gain, _ in SOUNDS:
        save(name, fn(), gain)
    write_page()
    for name, *_ in SOUNDS:
        with wave.open(str(OUT / name)) as w:
            pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16) / 32768
        rms = 20 * np.log10(np.sqrt(np.mean(pcm ** 2)) + 1e-9)
        peak = np.max(np.abs(pcm))
        print(f"{name:32s} {len(pcm) / SR:.2f} s  пик {peak:.2f}  rms {rms:6.1f} дБ")
