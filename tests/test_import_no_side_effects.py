"""Regression: importing library modules must NOT write to the production log.

`config.py` used to call `setup_logger()` at module level, so ANY
`import core_config` (and therefore `import opencode.client`, the services, or an
ad-hoc script) attached the real RotatingFileHandler to `bot.log`. These batch
probes leave `BOT_LOG_FILE` unset (so config resolves the production path) and
assert `bot.log` is byte-for-byte untouched.
"""

from pathlib import Path

from tests.seam_support import BatchCase, ProbeResult, run_script_batch

BOT_LOG = Path(__file__).resolve().parent.parent / "bot.log"


def _snapshot() -> tuple[int, int] | None:
    """Return (size, mtime_ns) of bot.log, or None when it does not exist."""
    if not BOT_LOG.exists():
        return None
    stat = BOT_LOG.stat()
    return stat.st_size, stat.st_mtime_ns


def _run(script: str, *, env: dict[str, str | None] | None = None) -> ProbeResult:
    case_env: dict[str, str | None] = {"BOT_LOG_FILE": None}
    if env is not None:
        case_env.update(env)
    results = run_script_batch([BatchCase(id="probe", script=script, env=case_env)])
    return results["probe"]


def test_import_config_does_not_touch_bot_log() -> None:
    before = _snapshot()
    result = _run("import core_config")
    assert result.returncode == 0, result.stderr
    assert _snapshot() == before


def test_import_opencode_client_does_not_touch_bot_log() -> None:
    before = _snapshot()
    result = _run("import opencode.client")
    assert result.returncode == 0, result.stderr
    assert _snapshot() == before


def test_import_opencode_server_package_does_not_touch_bot_log() -> None:
    before = _snapshot()
    result = _run("import services.opencode_server")
    assert result.returncode == 0, result.stderr
    assert _snapshot() == before


def test_import_server_lifecycle_does_not_touch_bot_log() -> None:
    before = _snapshot()
    result = _run("import services.server_lifecycle")
    assert result.returncode == 0, result.stderr
    assert _snapshot() == before


def test_import_does_not_configure_handlers() -> None:
    result = _run("import core_config; print(len(core_config.logger.handlers))")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "0"


def test_setup_logger_still_writes_to_configured_file(tmp_path: Path) -> None:
    """The app path keeps working: setup_logger() attaches the file handler."""
    log_file = tmp_path / "app.log"
    script = (
        "import core_config; core_config.setup_logger(); "
        "core_config.logger.warning('hola', extra={'event': 'probe_write'})"
    )
    result = _run(script, env={"BOT_LOG_FILE": str(log_file)})
    assert result.returncode == 0, result.stderr
    assert "probe_write" in log_file.read_text(encoding="utf-8")


def test_setup_logger_is_idempotent(tmp_path: Path) -> None:
    """Calling it twice must not duplicate handlers (entry point + embedder)."""
    log_file = tmp_path / "idempotent.log"
    script = (
        "import core_config; core_config.setup_logger(); core_config.setup_logger(); "
        "print(len(core_config.logger.handlers))"
    )
    result = _run(script, env={"BOT_LOG_FILE": str(log_file)})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "2"
