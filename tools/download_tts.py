# -*- coding: utf-8 -*-
"""Скачивает модель озвучки Silero v5 (русский, голоса xenia, eugene, kseniya, baya, aidar).

Запуск из корня проекта:  python tools/download_tts.py
Файл (около 145 МБ) кладётся в brain/models/silero/v5_ru.pt — туда же смотрит раздел [tts] в brain/config.toml.
Источник: models.silero.ai (проект snakers4/silero-models). Лицензия модели некоммерческая (CC BY-NC-SA 4.0):
для личного пса подходит, для продукта с продажей — нет.
Ещё для озвучки нужны пакеты из requirements-tts.txt (PyTorch и num2words).
Уже скачанный файл нужного размера пропускается, так что запускать повторно безопасно.
"""
from __future__ import annotations

import sys
import urllib.request
from pathlib import Path

URL = "https://models.silero.ai/models/tts/ru/v5_ru.pt"
DEST = Path(__file__).resolve().parent.parent / "brain" / "models" / "silero" / "v5_ru.pt"


def main() -> int:
    DEST.parent.mkdir(parents=True, exist_ok=True)
    try:
        with urllib.request.urlopen(urllib.request.Request(URL, method="HEAD"), timeout=30) as r:
            want = int(r.headers.get("Content-Length") or 0) or None
        if DEST.exists() and (want is None or DEST.stat().st_size == want):
            print("v5_ru.pt: уже есть, пропускаю")
            return 0
        part = DEST.with_name(DEST.name + ".part")
        print("v5_ru.pt: скачиваю" + (f" ({want / 1_000_000:.0f} МБ)" if want else ""))
        got = 0
        with urllib.request.urlopen(URL, timeout=60) as r, open(part, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
                got += len(chunk)
                if want:
                    print(f"\r  {got * 100 // want}%  ", end="", flush=True)
        print()
        if want and got != want:
            part.unlink(missing_ok=True)
            raise RuntimeError(f"скачалось {got} байт из {want}")
        part.replace(DEST)
    except Exception as e:  # noqa: BLE001 — любая сетевая ошибка → понятный текст
        print(f"\nНе получилось скачать: {e}\nМожно скачать файл вручную: {URL}\nи положить его в {DEST}")
        return 1
    print(f"Готово: {DEST}\nНе забудьте: pip install -r requirements-tts.txt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
