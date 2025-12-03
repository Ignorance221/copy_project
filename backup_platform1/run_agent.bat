@echo off
REM Запуск агента Backup Platform
cd /d "%~dp0"

REM Активируй виртуальное окружение, если нужно:
REM call venv\Scripts\activate

python -m agent.main

pause
