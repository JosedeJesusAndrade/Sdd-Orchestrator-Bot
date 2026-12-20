@echo off
REM Telegram Bridge - arranque manual de dos procesos concurrentes
REM Fallback Telegram (sin VPS). El producto principal es el APK Android
REM (docs/flet-apk.md); el taller dev-only de la UI es run_workshop.bat.
REM Levanta api_main.py (API /v1 y lifecycle del motor) y bot.py (cliente HTTP/SSE).
cd /d %~dp0
if exist ".venv\Scripts\activate.bat" (
    call .venv\Scripts\activate.bat
) else (
    echo (sin .venv, usando Python global)
)
echo Iniciando API (api_main.py)...
start "OpenCode API" cmd /c "python api_main.py"
echo Iniciando bot (bot.py)...
python bot.py
if %errorlevel% equ 42 (
    echo El bot solicito reinicio (/update). Vuelve a ejecutar run_bot.bat.
)
pause
