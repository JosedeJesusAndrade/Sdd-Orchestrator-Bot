@echo off
REM ================================================================
REM  Taller de desarrollo Flet (dev-only) - UI compartida APK+taller
REM
REM  Arranca flet_app/main.py con FLET_APP_RUNTIME=workshop para
REM  conservar .env y el loopback del taller de desarrollo.
REM
REM  NO es el producto: el producto se distribuye como APK Android
REM  (ver docs/flet-apk.md). Este script NO levanta la API ni el bot;
REM  ejecuta la API aparte con launcher.bat / run_bot.bat o
REM  api_main.py.
REM
REM  USO:     run_workshop.bat
REM  PREREQ:  pip install -e ".[dev,workshop]"
REM ================================================================
title SDD Orchestrator - Taller dev Flet (dev-only)
cd /d %~dp0

if exist ".venv\Scripts\activate.bat" (
    call .venv\Scripts\activate.bat
) else (
    echo (sin .venv, usando entorno global)
)

if not exist ".venv\Scripts\flet.exe" (
    echo [%time%] Falta el CLI de Flet en .venv. Instala: pip install -e "[dev,workshop]"
    pause
    exit /b 1
)

set "FLET_APP_RUNTIME=workshop"
echo [%time%] Taller dev Flet (dev-only): FLET_APP_RUNTIME=workshop
echo [%time%] La URL de la API sale de API_BASE_URL/.env o del default loopback del taller.
.venv\Scripts\flet.exe run flet_app/main.py
pause
