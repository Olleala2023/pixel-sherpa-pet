# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Пиксельный робопёс Sherpa для Windows: Tk-окно над панелью задач + голосовая справка через локальный сервис «мозг». Весь проект, комментарии, README и коммиты — по-русски.

## Команды

Из корня проекта, интерпретатором с пакетами из `requirements.txt` (обычно `.venv\Scripts\python`). Для вывода кириллицы в консоль ставить `PYTHONIOENCODING=utf-8`.

```powershell
python -m pip install pytest pytest-asyncio     # их нет в requirements.txt
python -m pytest                                 # все тесты (testpaths=tests, asyncio_mode=auto)
python -m pytest tests/test_server.py::test_health  # один тест (или -k <часть имени>)
pythonw sherpa_pet.py                            # питомец (второй экземпляр сам закроется — мьютекс)
python -m brain                                  # мозг вручную, 127.0.0.1:<port из brain/config.toml, 8765>
python -m sherpa.sprites                         # пересобрать кадры, GIF, Shimeji и sherpa.ico в assets/
```

Прочие скрипты разработки (`tools/`) описаны в README, раздел «Для разработчиков». Линтера и сборки нет.

## Архитектура

Два процесса, общаются по HTTP на 127.0.0.1:

- **Питомец** (`sherpa/`, вход `sherpa_pet.py` — на него смотрят ярлыки, не переносить). `pet.py` — окно, анимация по `root.after` (тик), физика падения, меню, напоминания, файл `sherpa-state.txt` для смены позы извне. Пёс **рисуется кодом** (`sprites.draw_chibi_frame`), PNG/GIF в `assets/` — лишь экспорт; при 4×/5× увеличение через `smooth.upscale`. Облачко — `bubble.py`, окна справки/истории/настроек — `voice_ui.py`, запись и HTTP-клиент мозга — `voice.py`. Диктовка в любую программу — `dictation.py` (хук клавиатуры `keyhook.py`, вставка `paste.py`, окошко-монитор `meter.py`, чистка `fillers.py`, команды/знаки голосом, словарь и стиль чата `postprocess.py`).
- **Мозг** (`brain/`, FastAPI + SQLite + pydantic-ai/OpenRouter + sherpa-onnx). `server.create_app(cfg)` собирает всё; `stt.py` — GigaAM + Silero VAD, живое распознавание кусками (`/listen`, `/listen/{id}`, `/listen/{id}/finish`), распознаватель защищён `stt_lock` и выгружается при простое; `llm.py` — запрос к нейронке и бесплатная проверка ключа/модели; `tools.py` — инструменты нейронки; `db.py` — история и расход; `keystore.py` — ключ в диспетчере учётных данных Windows (keyring); `config.py` — `brain/config.toml` (создаётся при первом запуске, пути без диска — от `brain/`).

Ключевые связи, которые видны только по нескольким файлам:

- `BrainClient` в `voice.py` сам запускает мозг (`Popen ... -m brain`, без окна) при первом запросе; порт читает из `brain/config.toml`. Мозг сам завершается после `brain_idle_exit_s` простоя и держит старый код — после правок `brain/` его нужно перезапустить (меню пса «Перезапустить мозг» → `/shutdown`).
- `/ask/stream` отдаёт NDJSON (дельты текста, `{"tool": имя}` при вызове инструмента — пёс пишет «Ищу файлы…» по `TOOL_LABELS` в `voice.py`, затем итог). Шаги нейронки ограничены `UsageLimits` (`MAX_REQUESTS`, `MAX_TOOL_CALLS` в `llm.py`); вызванные инструменты пишутся в колонку `tools` (новые колонки — через `LATER_COLS` в `db.py`). Веб-поиск — серверный инструмент OpenRouter (`WebSearchTool` через `NativeTool` в `llm.web_tools`, настройки `web_*` в конфиге): события о нём заранее не приходят, число поисков берётся из `provider_details.server_tool_use` (`llm.web_searches`). Чтение страницы — `web_fetch_tool` из pydantic-ai. Инструменты не исполняют побочные действия в мозге: напоминание кладётся в `deps.actions`, уходит в ответе полем `actions`, а исполняет его пёс (`root.after` в `pet.py`).
- Хук клавиатуры (`keyhook.KeyHook`) живёт в своём потоке и решает, глотать ли нажатие, в `Trigger.key` — там не должно быть ничего медленного (Windows снимает хук, если он отвечает долго). Свои `SendInput` помечены `keyhook.MARK` и хуком пропускаются. Окошко диктовки (`meter.Indicator`) не прячется через withdraw, а гаснет прозрачностью: показ окна мог бы отнять фокус, и Ctrl+V ушёл бы не туда.
- Озвучка ответов на голосовые вопросы: `brain/tts.py` (Silero v5 через PyTorch, `POST /speak` → WAV; `prepare_text` чистит разметку и раскрывает числа) и `sherpa/speech.py` в псе (речь потоком: `begin` → `feed(дельты ответа)` → `end`, каждое законченное предложение — отдельный `/speak`, по одному за раз в `_Worker`, куски играет `winsound` из временных файлов и сменяет таймер Tk; `/speak/warm` при начале записи грузит модель заранее; новый вопрос/запись обрывают речь, запоздавший синтез отбрасывается по номеру `gen`). torch и num2words — только в `requirements-tts.txt` (необязательно), модель — `tools/download_tts.py` → `brain/models/silero/` (в `PROTECTED` и `.gitignore`). Файл модели открывать через `open()`: PyTorch не читает путь с кириллицей. Голоса в меню — `prefs.VOICES`.
- Tk трогается только из главного потока: сеть и запись — в фоновых потоках, результат возвращается через `queue` + `after(50)` (`_Worker` в `voice.py`).
- Сброс расхода (`/stats/reset`) лишь ставит метку `stats_reset_at`; дневной лимит считается по реальным тратам за сегодня, чтобы сброс не снимал защиту.
- Ключ API никогда не отдаётся целиком: `/settings` возвращает только маску (`key_hint`), пустое поле при сохранении = ключ не меняется; сохранённый ключ важнее `OPENROUTER_API_KEY`.
- Журнал пса — `sherpa/log.py`: `sherpa-pet.log` в корне (логгер `sherpa`, подлоггеры `sherpa.keyhook/dictation/paste/voice/pet`; вращается), необработанные исключения (в т.ч. потоков и Tk) попадают туда же, пункт меню «Отчёт для поддержки…» собирает zip (`build_report`). В журнал не писать распознанный текст, заголовки окон и нажатые клавиши — только имя программы, длины, коды ошибок. Хук не логирует из колбэка, кроме первых трёх исключений: работа с файлом там замедлила бы клавиатуру.
- `updater.py`: обновление через `git pull` (если клон чистый, на `main`) или ZIP поверх файлов; список `PROTECTED` — что обновление никогда не трогает (`.venv`, `brain/data`, `brain/config.toml`, модель речи и т.п.). Новые пользовательские файлы данных добавлять туда и в `.gitignore`.
- `selfcheck.py`: проверка установки (пакеты из `requirements.txt`, модель GigaAM, озвучка = torch + num2words + модель Silero). `find_problems()` отдаёт `Problem` со списком шагов-команд Python, `run_steps()` их выполняет; пёс зовёт из `pet.check_install` (меню «Проверить установку» и тихо через 25 с после старта — после обновления пёс перезапускается, значит проверка идёт сама) и показывает облачко с кнопкой «Установить». Автоматически один и тот же набор предлагается один раз (`sherpa-selfcheck.json`). Новая обязательная зависимость или модель — добавить проверку сюда.

Протокол пёс ↔ мозг и схема БД подробно: `docs/голосовая-справка-ТЗ.md`. Карта проекта — `docs/голосовая-справка.canvas` (Obsidian).

## Тесты

Тесты покрывают в основном мозг (+ `prefs`, `smooth`, `updater`, а из диктовки — `keyhook.Trigger`, `fillers` и `postprocess`; хук, вставку и окошко проверять вживую). `tests/conftest.py` подменяет keyring (autouse), пути данных (`paths`), нейронку (`llm_calls`) и даёт `client` — `TestClient` над `create_app`. Новые тесты строить на этих фикстурах: боевые `brain/data/brain.db`, `config.toml`, ключ и сеть трогать нельзя. Если пути данных подменяются вручную, делать это до `load_config` / `create_app` (`bconf.CONFIG_PATH`, `server.DB_PATH`, `AUDIO_DIR` в обоих модулях).

## Не в git

`brain/data/` (БД, аудио, лог), `brain/config.toml`, `brain/models/gigaam-v3-e2e/` (скачивает `tools/download_model.py`), `sherpa-settings.json`, `sherpa-pet.log*`, `sherpa-update.json`, `sherpa-selfcheck.json`, `.sherpa-version`, `sherpa-state.txt`, `references/*/`.
