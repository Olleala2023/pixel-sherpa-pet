@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === Установка Шерпы ===
echo.

rem 1. Python
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
    echo Не найден Python. Установите Python 3.11 или новее с https://www.python.org/downloads/
    echo и поставьте галочку "Add python.exe to PATH". Потом запустите этот файл ещё раз.
    goto :fail
)

rem 2. Виртуальное окружение .venv — зависимости ставятся в него, а не в систему
if not exist ".venv\Scripts\python.exe" (
    echo Создаю окружение .venv ...
    %PY% -m venv .venv || goto :fail
)

rem 3. Пакеты
echo Ставлю пакеты из requirements.txt ...
".venv\Scripts\python.exe" -m pip install --upgrade pip || goto :fail
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :fail

rem 4. Модель распознавания речи - по желанию (около 225 МБ)
echo.
if exist "brain\models\gigaam-v3-e2e\model.int8.onnx" (
    echo Модель распознавания речи уже установлена.
    goto :modeldone
)
echo Локальное распознавание речи (чтобы говорить с Шерпой голосом).
echo   Модель:  GigaAM v3 e2e - русский язык, с заглавными буквами и знаками препинания
echo   Размер:  около 225 МБ, скачивается с Hugging Face
echo   Работает на вашем компьютере, без интернета; аудио никуда не отправляется.
echo.
echo Установить эту модель?   1 - да, установить    2 - нет, пропустить
choice /c 12 /n >nul
if errorlevel 2 goto :skipmodel
echo.
echo Скачиваю модель GigaAM v3 e2e ...
".venv\Scripts\python.exe" tools\download_model.py || goto :fail
goto :modeldone

:skipmodel
echo.
echo Модель пропущена. Питомец будет работать, но голосом спросить не получится.
echo Установить её позже:  .venv\Scripts\python.exe tools\download_model.py

:modeldone

rem 5. Озвучка ответов - по желанию (PyTorch около 200 МБ + модель около 145 МБ)
echo.
set "TTS_PKG=0"
".venv\Scripts\python.exe" -c "import torch, num2words" >nul 2>nul && set "TTS_PKG=1"
if "%TTS_PKG%"=="1" if exist "brain\models\silero\v5_ru.pt" (
    echo Озвучка ответов уже установлена.
    goto :ttsdone
)
echo Озвучка ответов: Шерпа читает ответы вслух голосом Silero.
echo   Нужно:   PyTorch и num2words - около 200 МБ, модель Silero v5 - около 145 МБ
echo   Работает на вашем компьютере, без интернета; текст никуда не отправляется.
echo   Лицензия модели некоммерческая, для личного использования это не мешает.
echo.
echo Установить озвучку?   1 - да, установить    2 - нет, пропустить
choice /c 12 /n >nul
if errorlevel 2 goto :ttsskip
echo.
echo Ставлю PyTorch и num2words из requirements-tts.txt ...
".venv\Scripts\python.exe" -m pip install -r requirements-tts.txt || goto :ttsfail
echo.
echo Скачиваю модель Silero v5 ...
".venv\Scripts\python.exe" tools\download_tts.py || goto :ttsfail
goto :ttsdone

:ttsskip
echo.
echo Озвучка пропущена. Питомец будет работать, но ответы вслух читать не станет.
echo Установить её позже:
echo   .venv\Scripts\python.exe -m pip install -r requirements-tts.txt
echo   .venv\Scripts\python.exe tools\download_tts.py
goto :ttsdone

:ttsfail
echo.
echo Озвучка не установилась, причина выше. Остальное работает.
echo Повторить: запустите этот файл ещё раз - готовое он пропустит.

:ttsdone
echo.
echo Готово. Запускайте питомца файлом Запустить_Шерпу.bat.
echo Ключ OpenRouter введите в окне "Настройки" (правый щелчок по псу).
pause
exit /b 0

:fail
echo.
echo Установка не завершена, причина выше.
pause
exit /b 1
