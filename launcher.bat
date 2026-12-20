@echo off
REM ================================================================
REM  OpenCode Telegram Bridge — Launcher de dos procesos (API + bot)
REM
REM  Levanta api_main.py (dueno unico del core, guard y motor OpenCode)
REM  y bot.py (cliente HTTP/SSE puro) en paralelo. Si el bot sale con
REM  codigo 42 (/update), hace git pull y reinicia SOLO el bot; la API
REM  y el motor siguen corriendo.
REM
REM  USO:         launcher.bat
REM  ALTERNATIVA: run_bot.bat (arranque manual de ambos procesos)
REM
REM  Contexto: Telegram es el fallback sin VPS; el producto principal
REM  es el APK Android (docs/flet-apk.md) y el taller dev-only de la UI
REM  compartida es run_workshop.bat.
REM ================================================================
title OpenCode Telegram Bridge Launcher (API + Bot)
cd /d %~dp0

:: Ensure GitHub CLI (gh) is in PATH — winget installs it to Program Files\GitHub CLI
:: which may not be in PATH for processes spawned before winget finished
set "PATH=C:\Program Files\GitHub CLI;%PATH%"

if exist ".venv\Scripts\activate.bat" (
    call .venv\Scripts\activate.bat
) else (
    echo [%time%] (sin .venv, usando Python global)
)

echo [%time%] Iniciando API (api_main.py)...
start "OpenCode API" cmd /c "python api_main.py"

:start_bot
echo [%time%] Iniciando bot (bot.py)...
python bot.py

:: Python se cerro — evaluar codigo de salida del bot
if %errorlevel% equ 42 (
    echo.
    echo [%time%] ============================================
    echo [%time%]  Comando /update recibido desde Telegram
    echo [%time%]  Descargando ultimos cambios de GitHub...
    echo [%time%]  La API y el motor siguen en ejecucion.
    echo [%time%] ============================================

    git checkout main
    git pull origin main

    echo.
    echo [%time%] Reiniciando SOLO el bot en 3 segundos...
    timeout /t 3 >nul
    goto start_bot
)

echo.
echo [%time%] El bot se apago normalmente o hubo un error.
echo [%time%] La API sigue corriendo en su propia ventana; cierrala si ya no la necesitas.
echo.
pause
