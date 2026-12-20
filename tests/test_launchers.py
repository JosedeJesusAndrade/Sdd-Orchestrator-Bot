"""Static guards for the two-process Windows launch scripts (Phase 4.4)."""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_LAUNCHER = _ROOT / "launcher.bat"
_RUN_BOT = _ROOT / "run_bot.bat"
_RUN_WORKSHOP = _ROOT / "run_workshop.bat"


def test_launcher_starts_api_and_bot_and_restarts_only_the_bot() -> None:
    text = _LAUNCHER.read_text(encoding="utf-8")

    assert "start " in text
    assert "python api_main.py" in text
    assert "python bot.py" in text
    assert "if %errorlevel% equ 42 (" in text
    assert "goto start_bot" in text
    assert "fallback" in text.lower()

    api_launch = text.index("python api_main.py")
    bot_loop = text.index(":start_bot")
    bot_launch = text.index("python bot.py", bot_loop)
    restart_jump = text.index("goto start_bot", bot_loop)
    assert api_launch < bot_loop < bot_launch < restart_jump
    assert "python api_main.py" not in text[restart_jump:]


def test_run_bot_starts_both_processes_manually() -> None:
    text = _RUN_BOT.read_text(encoding="utf-8")

    assert "python api_main.py" in text
    assert "python bot.py" in text
    assert "start " in text
    assert "42" in text
    assert "fallback" in text.lower()


def test_run_workshop_starts_dev_only_workshop_with_explicit_runtime() -> None:
    assert _RUN_WORKSHOP.is_file(), "run_workshop.bat launcher missing"
    text = _RUN_WORKSHOP.read_text(encoding="utf-8")

    assert "FLET_APP_RUNTIME=workshop" in text
    assert ".venv\\Scripts\\flet.exe" in text
    assert "flet.exe run flet_app/main.py" in text
    assert 'pip install -e "[dev,workshop]"' in text
    assert "dev-only" in text
    # Dev-only workshop: never starts the API or the Telegram fallback.
    assert "python api_main.py" not in text
    assert "python bot.py" not in text
    assert "start " not in text
