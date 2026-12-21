"""Boundary tests for the core/Telegram config split (core-isolation item 3a).

These prove the frontend-agnostic core is importable with ZERO Telegram
environment, that ``telegram_config`` has no import-time side effects, and that
every symbol now lives in exactly one half of the split.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from core_config import resolve_opencode_cmd
from tests.seam_support import (
    BatchCase,
    ImportProbeCache,
    ProbeResult,
    loaded_modules,
    run_script_batch,
)

_NO_ALLOW_CASES: dict[str, tuple[str, ...]] = {
    "core_config": ("core_config",),
    "composition": ("services.composition",),
    "telegram_config": ("telegram_config",),
    "core_group": (
        "core_config",
        "services.chat_view",
        "services.prompt_service",
        "services.session_service",
        "services.settings_service",
        "formatting.markdown",
    ),
}

_TYPED_CONFIG_SCRIPT = (
    "from telegram_config import load_telegram_config\n"
    "cfg = load_telegram_config()\n"
    "print(cfg.allowed_chat_ids)\n"
    "print(cfg.max_message_length)\n"
)

_SYMBOL_SPLIT_SCRIPT = (
    "import core_config, telegram_config\n"
    "core = ['BASE_DIR', 'OPENCODE_BACKEND', 'OPENCODE_WORKDIR',\n"
    "        'OPENCODE_TIMEOUT', 'OPENCODE_CMD', 'OPENCODE_SERVER_HOST',\n"
    "        'OPENCODE_SERVER_PORT', 'OPENCODE_PASSWORD',\n"
    "        'OPENCODE_SERVER_PASSWORD',\n"
    "        'OPENCODE_SERVER_BINARY', 'OPENCODE_SERVER_ALLOW_REMOTE',\n"
    "        'OPENCODE_PERMISSION_TIMEOUT', 'OPENAI_API_KEY', 'DEFAULT_MODEL',\n"
    "        'SESSIONS_PATH', 'DEFAULT_SESSION_NAME', 'PROGRESS_UPDATE_INTERVAL',\n"
    "        'INTERNAL_SUBPROCESS_TIMEOUT', 'EXPLORE_DB', 'setup_logger',\n"
    "        'resolve_model']\n"
    "view = ['TELEGRAM_BOT_TOKEN', 'ALLOWED_CHAT_IDS',\n"
    "        'TELEGRAM_MAX_MESSAGE_LENGTH', 'CONTAINER_KEY',\n"
    "        'CONNECTIVITY_CHECK_INTERVAL', 'CONNECTIVITY_FIRST_CHECK_DELAY',\n"
    "        'load_telegram_config']\n"
    "missing_core = [n for n in core if not hasattr(core_config, n)]\n"
    "missing_view = [n for n in view if not hasattr(telegram_config, n)]\n"
    "leaked_view = [n for n in view if hasattr(core_config, n)]\n"
    "print(missing_core, missing_view, leaked_view)\n"
)


@pytest.fixture(scope="module")
def no_allow_probes(import_probes: ImportProbeCache) -> dict[str, ProbeResult]:
    return import_probes.probe_batch(_NO_ALLOW_CASES, env={"ALLOWED_CHAT_IDS": ""})


@pytest.fixture(scope="module")
def script_probes() -> dict[str, ProbeResult]:
    return run_script_batch(
        [
            BatchCase(
                id="typed_config",
                script=_TYPED_CONFIG_SCRIPT,
                env={"ALLOWED_CHAT_IDS": "111,222"},
            ),
            BatchCase(
                id="symbol_split",
                script=_SYMBOL_SPLIT_SCRIPT,
                env={"ALLOWED_CHAT_IDS": "111"},
            ),
        ]
    )


def test_import_core_config_without_allow_list(
    no_allow_probes: dict[str, ProbeResult],
) -> None:
    result = no_allow_probes["core_config"]
    assert result.returncode == 0, result.stderr


def test_import_services_composition_without_allow_list(
    no_allow_probes: dict[str, ProbeResult],
) -> None:
    result = no_allow_probes["composition"]
    assert result.returncode == 0, result.stderr


def test_services_composition_does_not_load_telegram(
    no_allow_probes: dict[str, ProbeResult],
) -> None:
    result = no_allow_probes["composition"]
    assert result.returncode == 0, result.stderr
    assert loaded_modules(result) == set()


def test_import_telegram_config_without_allow_list(
    no_allow_probes: dict[str, ProbeResult],
) -> None:
    """The view module imports cleanly; the fail-fast is explicit, not import-time."""
    result = no_allow_probes["telegram_config"]
    assert result.returncode == 0, result.stderr


def test_core_modules_do_not_load_telegram(
    no_allow_probes: dict[str, ProbeResult],
) -> None:
    result = no_allow_probes["core_group"]
    assert result.returncode == 0, result.stderr
    assert loaded_modules(result) == set()


def test_load_telegram_config_returns_typed_config(
    script_probes: dict[str, ProbeResult],
) -> None:
    result = script_probes["typed_config"]
    assert result.returncode == 0, result.stderr
    lines = result.stdout.strip().splitlines()
    assert lines[0] == "(111, 222)"
    assert lines[1] == "4000"


def test_symbols_live_in_the_right_half(
    script_probes: dict[str, ProbeResult],
) -> None:
    result = script_probes["symbol_split"]
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[] [] []"


def test_dangling_minimax_aliases_are_gone() -> None:
    """MD-06: the absent MiniMax M2.7 aliases no longer resolve."""
    from core_config import DEFAULT_MODEL, MODEL_ALIASES, resolve_model

    minimax = MODEL_ALIASES["minimax"]
    for dangling in ("m27", "m27-fast", "minimax-m27", "minimax-m27-highspeed"):
        assert dangling not in minimax
        assert resolve_model(dangling) == dangling

    assert resolve_model("flash") == "deepseek/deepseek-flash"
    assert resolve_model("m3") == "minimax/MiniMax-M3"
    assert DEFAULT_MODEL == "deepseek/deepseek-flash"


def test_flet_main_imports_without_telegram_vars(
    tmp_path: Path,
    import_probes: ImportProbeCache,
) -> None:
    """Prove the Flet entry point does not depend on any Telegram config."""
    env = {
        "ALLOWED_CHAT_IDS": "",
        "BOT_LOG_FILE": str(tmp_path / "flet-import.log"),
    }
    result = import_probes.probe("flet_app.main", env=env)
    assert result.returncode == 0, result.stderr


def _raise_no_home(_self: Path) -> Path:
    raise RuntimeError("Could not determine home directory.")


def test_resolve_opencode_cmd_tolerates_expanduser_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression: a home-resolution failure on the Windows npm path never crashes.

    Reproduces the Linux CI crash where ``Path("~\\AppData/Roaming/npm/...")``
    had no resolvable home directory. The Windows candidate must be skipped and
    the portable fallback returned.
    """
    monkeypatch.delenv("OPENCODE_CMD", raising=False)
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(Path, "expanduser", _raise_no_home)

    assert resolve_opencode_cmd() == "opencode"


def test_resolve_opencode_cmd_skips_windows_npm_path_on_posix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Windows-only npm path is not even probed on POSIX platforms."""
    monkeypatch.delenv("OPENCODE_CMD", raising=False)
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.setattr(os, "name", "posix")

    def _unexpected_expanduser(_self: Path) -> Path:
        raise AssertionError("expanduser must not be called on posix")

    monkeypatch.setattr(Path, "expanduser", _unexpected_expanduser)

    assert resolve_opencode_cmd() == "opencode"
