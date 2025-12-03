@echo off
REM Запуск сервера Backup Platform без auto-reload (более стабильный режим)
cd /d "%~dp0"

REM Активируй виртуальное окружение, если нужно:
REM call venv\Scripts\activate

python -m uvicorn server.main:app --host 127.0.0.1 --port 8000 --timeout-keep-alive 5

pause
