"""Storage/logging safety tests (R-STO-01/02; D5).

Hermetic: every path lives under ``tmp_path`` and every fresh-interpreter probe
runs through ``seam_support.run_script_batch`` with a clean environment.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import core_config
from tests.seam_support import BatchCase, run_script_batch

_MODULE_DIR = Path(core_config.__file__).resolve().parent


def _snapshot(path: Path) -> tuple[int, int] | None:
    if not path.exists():
        return None
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def test_resolve_log_file_precedence() -> None:
    cache = r"C:\cache"
    temp = r"C:\temp"
    explicit = r"C:\explicit\app.log"

    assert core_config.resolve_log_file({"BOT_LOG_FILE": explicit}) == Path(explicit)
    assert (
        core_config.resolve_log_file(
            {
                "BOT_LOG_FILE": "",
                "FLET_APP_STORAGE_CACHE": cache,
                "FLET_APP_STORAGE_TEMP": temp,
            }
        )
        == Path(cache) / "bot.log"
    )
    assert (
        core_config.resolve_log_file(
            {"BOT_LOG_FILE": "  ", "FLET_APP_STORAGE_CACHE": "", "FLET_APP_STORAGE_TEMP": temp}
        )
        == Path(temp) / "bot.log"
    )
    assert core_config.resolve_log_file({}) == _MODULE_DIR / "bot.log"


def test_resolve_session_db_uses_storage_data_or_module_fallback() -> None:
    data = r"C:\data"
    assert core_config.resolve_session_db({"FLET_APP_STORAGE_DATA": data}) == (
        Path(data) / "sessions.json"
    )
    assert core_config.resolve_session_db({"FLET_APP_STORAGE_DATA": ""}) == (
        _MODULE_DIR / "sessions.json"
    )
    assert core_config.resolve_session_db({}) == _MODULE_DIR / "sessions.json"


def test_module_path_constants_are_derived_from_resolvers() -> None:
    assert core_config.LOG_FILE.parent == core_config.LOG_DIR
    assert core_config.SESSIONS_PATH == core_config.SESSION_DB
    assert core_config.LOG_FILE.suffix == ".log"
    assert core_config.SESSION_DB.name == "sessions.json"


@pytest.mark.architecture
def test_import_and_logging_use_storage_cache_without_touching_repo(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    log_file = cache_dir / "bot.log"
    repo_log = _MODULE_DIR / "bot.log"
    before = _snapshot(repo_log)
    env: dict[str, str | None] = {
        "BOT_LOG_FILE": None,
        "FLET_APP_STORAGE_CACHE": str(cache_dir),
        "FLET_APP_STORAGE_TEMP": None,
    }
    import_script = (
        "import core_config\n"
        "print('LOG=' + str(core_config.LOG_FILE))\n"
        "print('HANDLERS=' + str(len(core_config.logger.handlers)))\n"
        "print('EXISTS=' + str(core_config.LOG_FILE.exists()))\n"
    )
    write_script = (
        "import logging\n"
        "import logging.handlers\n"
        "import core_config\n"
        "core_config.setup_logger()\n"
        "core_config.setup_logger()\n"
        "core_config.logger.warning('hola', extra={'event': 'probe_storage_cache'})\n"
        "print('HANDLERS=' + str(len(core_config.logger.handlers)))\n"
        "print('ROTATING=' + str(any(\n"
        "    isinstance(h, logging.handlers.RotatingFileHandler)\n"
        "    for h in core_config.logger.handlers\n"
        ")))\n"
    )
    results = run_script_batch(
        [
            BatchCase(id="import", script=import_script, env=env),
            BatchCase(id="write", script=write_script, env=env),
        ]
    )

    imported = results["import"]
    assert imported.returncode == 0, imported.stderr or imported.error
    lines = imported.stdout.splitlines()
    assert f"LOG={log_file}" in lines
    assert "HANDLERS=0" in lines
    assert "EXISTS=False" in lines

    wrote = results["write"]
    assert wrote.returncode == 0, wrote.stderr or wrote.error
    write_lines = wrote.stdout.splitlines()
    assert "HANDLERS=2" in write_lines
    assert "ROTATING=True" in write_lines
    assert log_file.is_file()
    assert "probe_storage_cache" in log_file.read_text(encoding="utf-8")
    assert _snapshot(repo_log) == before


@pytest.mark.architecture
def test_setup_logger_unwritable_path_falls_back_to_console(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    log_path = blocker / "bot.log"
    script = (
        "import logging\n"
        "import logging.handlers\n"
        "import core_config\n"
        "core_config.setup_logger()\n"
        "core_config.logger.warning('hola', extra={'event': 'probe_fallback'})\n"
        "print('HANDLERS=' + str(len(core_config.logger.handlers)))\n"
        "print('ROTATING=' + str(any(\n"
        "    isinstance(h, logging.handlers.RotatingFileHandler)\n"
        "    for h in core_config.logger.handlers\n"
        ")))\n"
    )
    env: dict[str, str | None] = {
        "BOT_LOG_FILE": str(log_path),
        "FLET_APP_STORAGE_CACHE": None,
        "FLET_APP_STORAGE_TEMP": None,
    }
    results = run_script_batch([BatchCase(id="fallback", script=script, env=env)])
    result = results["fallback"]

    assert result.returncode == 0, result.stderr or result.error
    lines = result.stdout.splitlines()
    assert "HANDLERS=1" in lines
    assert "ROTATING=False" in lines
    assert "probe_fallback" in result.stdout
