"""Frontend-agnostic core configuration.

This module is the *core* half of the old ``config.py`` split (item 3a of
``core-isolation``). It holds everything a headless embedder needs — paths,
logging, the OpenCode/client settings, OpenAI, models and session storage —
and it NEVER fails fast at import time. There is no ``ALLOWED_CHAT_IDS`` here
and no ``SystemExit``: importing ``core_config`` (or any ``services.*`` that
depend on it) must succeed with zero Telegram environment.

The Telegram-only settings live in ``telegram_config`` (the *view*), which owns
the explicit ``load_telegram_config()`` fail-fast called by the entry points.
"""

import logging
import logging.handlers
import os
import sys
from collections.abc import Mapping
from pathlib import Path

from dotenv import load_dotenv

# ─── Paths ───
BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
load_dotenv(ENV_PATH)

#: Packaged Flet storage directories (writable on Android, absent in dev).
FLET_APP_STORAGE_CACHE_ENV = "FLET_APP_STORAGE_CACHE"
FLET_APP_STORAGE_TEMP_ENV = "FLET_APP_STORAGE_TEMP"
FLET_APP_STORAGE_DATA_ENV = "FLET_APP_STORAGE_DATA"


def _storage_dir(source: Mapping[str, str], name: str) -> Path | None:
    raw = source.get(name)
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    return Path(text)


def resolve_log_file(env: Mapping[str, str] | None = None) -> Path:
    """Resolve the log file without any I/O (storage-safe for packaged apps).

    Precedence: explicit ``BOT_LOG_FILE`` > ``FLET_APP_STORAGE_CACHE`` >
    ``FLET_APP_STORAGE_TEMP`` > the module directory (dev fallback).
    """
    source = os.environ if env is None else env
    override = source.get("BOT_LOG_FILE")
    if isinstance(override, str) and override.strip():
        return Path(override.strip())
    cache = _storage_dir(source, FLET_APP_STORAGE_CACHE_ENV)
    if cache is not None:
        return cache / "bot.log"
    temp = _storage_dir(source, FLET_APP_STORAGE_TEMP_ENV)
    if temp is not None:
        return temp / "bot.log"
    return BASE_DIR / "bot.log"


def resolve_session_db(env: Mapping[str, str] | None = None) -> Path:
    """Resolve the sessions JSON path (writable storage or module fallback)."""
    source = os.environ if env is None else env
    data = _storage_dir(source, FLET_APP_STORAGE_DATA_ENV)
    if data is not None:
        return data / "sessions.json"
    return BASE_DIR / "sessions.json"


# ─── Logging ───
# IMPORTANT: importing this module has ZERO logging side effects. The
# `opencode_bot` logger is created unconfigured on purpose; `setup_logger()`
# is called explicitly and exactly once by each entry point (bot.py,
# flet_app/main.py) as its first action. Before that call records fall through
# to logging.lastResort (stderr) — they are NEVER written to bot.log just
# because some script imported the library. tests/conftest.py also calls it
# (with BOT_LOG_FILE redirected to a temp path) as belt-and-suspenders.
LOG_FILE = resolve_log_file()
LOG_DIR = LOG_FILE.parent
START_TIME = None  # set at startup

# Swallowed-exception logging verbosity — THE one knob controlling every
# log_exception() record (namespace `opencode_bot.swallowed.*`). Set it to
# logging.WARNING to silence all recovered-exception traces at once; DEBUG
# (default) keeps them visible in development. Deliberately a module constant
# (no env override): one typed, greppable place to flip.
#
# END-TO-END: this knob only works because the handlers below are set to DEBUG
# (they never filter). Verbosity is controlled by LOGGERS, not handlers — the
# `opencode_bot` logger at INFO sets normal verbosity, and this knob controls
# swallowed verbosity. If a handler were set to INFO it would drop DEBUG
# records regardless of this value (the #358 gotcha).
SWALLOWED_LOG_LEVEL = logging.DEBUG

# Output format for ALL handlers: "text" (key=value, default) or "json".
# Text is for humans (grep-friendly); JSON is for machines (jq / future
# Loki-Sentry shipping). Unknown values fall back to text.
# Normalized (strip + lower) so " JSON " from a .env file still works; the
# fallback path is only for real typos.
LOG_FORMAT = os.getenv("BOT_LOG_FORMAT", "text").strip().lower()

# The app logger exists at import time (modules call get_module_logger() while
# being imported) but has NO handlers until an entry point calls setup_logger().
logger = logging.getLogger("opencode_bot")
_logger_configured = False


def setup_logger(log_file: Path | str | None = None) -> logging.Logger:
    """Configure rotating file + console logger with structured key=value format.

    Idempotent: the entry points call it once, tests/conftest.py calls it once,
    and a second call must not duplicate handlers (and must not re-open the
    log file). This function is the ONLY place that attaches the production
    file handler; importing this module never does.

    Storage-safe (R-STO-01): when the file handler cannot be opened (read-only
    bundle, missing parent, permission error) the logger degrades to console
    only instead of crashing. The console handler is ALWAYS attached.

    Why two different handlers?
      - Console: minimal prefix (timestamp + level + message). Interactive
        use — no need to grep by request_id, just scan the terminal.
      - File: includes [req=...] for correlation and full logger name for
        forensic search via `grep event=session_created bot.log`.

    Formatters are chosen by LOG_FORMAT (BOT_LOG_FORMAT): text renders
    extra={} fields as `key=value` pairs before the message; json emits one
    JSON object per line. Templates are only used in text mode. See
    utils/logging.py for details.
    """
    global _logger_configured
    if _logger_configured:
        return logger

    logger.setLevel(logging.INFO)

    # Import from utils here to avoid circular import (core_config is loaded
    # very early, before utils may be fully initialized).
    from utils.logging import RequestIdFilter, make_formatter

    # Forgiving resolution: a typo must never crash the bot (falls back to
    # text); the warning below records that it happened.
    fmt = LOG_FORMAT if LOG_FORMAT in ("text", "json") else "text"

    # ── Console handler (no request_id — too noisy for interactive use) ──
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(logging.DEBUG)
    console_fmt = make_formatter(
        fmt,
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    console_handler.setFormatter(console_fmt)
    logger.addHandler(console_handler)

    # ── File handler (with request_id for forensic correlation) ──
    target = LOG_FILE if log_file is None else Path(log_file)
    file_handler: logging.handlers.RotatingFileHandler | None = None
    try:
        file_handler = logging.handlers.RotatingFileHandler(
            target, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
    except OSError:
        logger.warning(
            "No se pudo abrir el archivo de log %s; usando solo consola.",
            target,
            extra={
                "event": "log_file_handler_failed",
                "log_file": str(target),
            },
        )
    if file_handler is not None:
        file_handler.setLevel(logging.DEBUG)
        file_handler.addFilter(RequestIdFilter())
        file_fmt = make_formatter(
            fmt,
            "%(asctime)s [%(levelname)s] [req=%(request_id)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        file_handler.setFormatter(file_fmt)
        logger.addHandler(file_handler)

    # One-knob switch for swallowed-exception logging (see SWALLOWED_LOG_LEVEL).
    # Children (`opencode_bot.swallowed.<module>`) inherit this level.
    logging.getLogger("opencode_bot.swallowed").setLevel(SWALLOWED_LOG_LEVEL)

    # Emitted AFTER attaching handlers on purpose: before that, the record
    # would only reach logging.lastResort (stderr) and never bot.log.
    if fmt != LOG_FORMAT:
        logger.warning(
            "BOT_LOG_FORMAT inválido: %r. Se usará 'text'.",
            LOG_FORMAT,
            extra={"event": "log_format_fallback", "bogus_format": LOG_FORMAT},
        )

    _logger_configured = True
    return logger


# NOTE: no setup_logger() call here — see the "importing has zero logging side
# effects" note in the Logging section above. Entry points own the call.

# ─── OpenCode ───
OPENCODE_WORKDIR = os.getenv("OPENCODE_WORKDIR", str(BASE_DIR))
OPENCODE_TIMEOUT = int(os.getenv("OPENCODE_TIMEOUT", "300"))
# How long the backend waits for the SSE stream to CONNECT before failing the
# prompt (a setup step, not the idle deadline). The old 2.0 s was too aggressive
# for the server's first-turn warm-up and killed healthy prompts; 8.0 s gives it
# room. Deliberately in the 5-10 s band; override with OPENCODE_SSE_CONNECT_TIMEOUT.
OPENCODE_SSE_CONNECT_TIMEOUT = float(os.getenv("OPENCODE_SSE_CONNECT_TIMEOUT", "8.0"))


def resolve_opencode_cmd() -> str:
    """Find the opencode executable.

    Portable by construction: ``shutil.which("opencode")`` is the candidate that
    resolves on Linux (the production VPS). The ``AppData/Roaming/npm`` entry is
    only a Windows dev-machine convenience; it is considered only on Windows, and
    ``Path.expanduser`` failures (no resolvable home directory) are tolerated, so
    the Linux path degrades gracefully instead of crashing at import time.
    """
    import shutil

    candidates: list[tuple[str, str | None]] = [
        ("OPENCODE_CMD env var", os.getenv("OPENCODE_CMD")),
        ("shutil.which('opencode')", shutil.which("opencode")),
        ("shutil.which('opencode.cmd')", shutil.which("opencode.cmd")),
    ]
    if os.name == "nt":
        try:
            known_npm_path = Path(r"~\AppData\Roaming\npm\opencode.cmd").expanduser()
        except (RuntimeError, OSError, KeyError):
            pass
        else:
            candidates.append(("known npm path", str(known_npm_path)))
    for _source, path in candidates:
        if path and Path(path).is_file():
            return path
    return "opencode"


OPENCODE_CMD = os.getenv("OPENCODE_CMD") or resolve_opencode_cmd()

# ─── OpenCode server (v2 HTTP API) ───
# No import-time fail-fast here: library imports must stay side-effect free.
# OpenCodeServerManager.ensure_running() raises OpenCodeServerConfigError when
# the password is empty, so both entry points fail before serving.
OPENCODE_SERVER_HOST = os.getenv("OPENCODE_SERVER_HOST", "127.0.0.1")
OPENCODE_SERVER_PORT = int(os.getenv("OPENCODE_SERVER_PORT", "4096"))


def resolve_opencode_password(env: Mapping[str, str] | None = None) -> str:
    """Resolve the server Basic-auth password: preferred wins, legacy falls back.

    ``OPENCODE_PASSWORD`` (v2) is preferred when non-empty; an absent/empty
    value falls back to the legacy ``OPENCODE_SERVER_PASSWORD``. Pass ``env``
    to evaluate a snapshot without touching the process environment.
    """
    source = os.environ if env is None else env
    preferred = source.get("OPENCODE_PASSWORD", "")
    if isinstance(preferred, str) and preferred:
        return preferred
    legacy = source.get("OPENCODE_SERVER_PASSWORD", "")
    return legacy if isinstance(legacy, str) else ""


#: Resolved Basic-auth password (preferred ``OPENCODE_PASSWORD``, legacy fallback).
OPENCODE_PASSWORD = resolve_opencode_password()
#: Legacy symbol kept exported for compatibility; raw env value.
OPENCODE_SERVER_PASSWORD = os.getenv("OPENCODE_SERVER_PASSWORD", "")
OPENCODE_SERVER_BINARY = os.getenv("OPENCODE_SERVER_BINARY") or OPENCODE_CMD
# Opt-in escape hatch for the loopback guard. The bot is the only client of the
# agent, so a non-loopback host is rejected unless this is explicitly enabled.
# It exists ONLY for deployments where the bot and the agent run on different
# machines; clients (Telegram, APK) must still talk to the bot, never to the
# engine. Validation happens at server construction, not at import time.
OPENCODE_SERVER_ALLOW_REMOTE = os.getenv("OPENCODE_SERVER_ALLOW_REMOTE", "").strip().lower() in {
    "1",
    "true",
    "yes",
}
# How long a permission dialog may wait for a human before auto-rejecting.
# 0 (default) = wait INDEFINITELY for the human (no deadline while the dialog
# is open): the agent must not proceed without consent, even if it takes hours.
# A positive value N = auto-reject after N seconds as a safety net, so the
# agent never stays blocked forever when nobody answers. Tune it to your
# workflow: while a dialog is open the prompt's OPENCODE_TIMEOUT is suspended,
# so a human wait never consumes the prompt budget.
OPENCODE_PERMISSION_TIMEOUT = int(os.getenv("OPENCODE_PERMISSION_TIMEOUT", "0"))
OPENCODE_BACKEND = os.getenv("OPENCODE_BACKEND", "server").strip().lower()

# ─── OpenAI ───
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")

# ─── Models ───
DEFAULT_MODEL = "deepseek/deepseek-flash"
MODEL_ALIASES = {
    "deepseek": {
        "pro": "deepseek/deepseek-v4-pro",
        "flash": "deepseek/deepseek-flash",
        "deepseek-v4-pro": "deepseek/deepseek-v4-pro",
        "deepseek-flash": "deepseek/deepseek-flash",
    },
    "minimax": {
        "m3": "minimax/MiniMax-M3",
        "minimax-m3": "minimax/MiniMax-M3",
    },
}


def resolve_model(alias_or_full: str) -> str:
    for _provider, aliases in MODEL_ALIASES.items():
        if alias_or_full in aliases:
            return aliases[alias_or_full]
    return alias_or_full


# ─── Sessions ───
SESSION_DB = resolve_session_db()
SESSIONS_PATH = SESSION_DB  # alias for SessionStore

# ── Constants  ──────────────────────────────────────
DEFAULT_SESSION_NAME = "default"
PROGRESS_UPDATE_INTERVAL = 5  # seconds between "procesando..." updates
INTERNAL_SUBPROCESS_TIMEOUT = 10  # seconds for opencode session list / db queries

# DB schema exploration at startup (bot.py). False by default; set EXPLORE_DB=1.
EXPLORE_DB = os.getenv("EXPLORE_DB", "").lower() in ("1", "true", "yes")


# ─── API knobs (bot-api change, Phase 1) ───────────────────────────────
# Defensive parsing: an invalid value falls back to its default and logs a WARN.
# Importing this module NEVER raises ``SystemExit`` because of these knobs — the
# frontend-agnostic import contract (see the module docstring) forbids it.
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})


def _warn_invalid_env(name: str, raw: object, default: object) -> None:
    """Log a WARN for an unparseable env value that is falling back to default."""
    logger.warning(
        "Invalid %s value %r; using default %r.",
        name,
        raw,
        default,
        extra={
            "event": "config_invalid_default",
            "config_key": name,
            "raw_value": raw,
            "default_value": default,
        },
    )


def _flag(raw: str | None, default: bool = False) -> bool:
    """Parse a boolean-ish env value; unknown/empty values fall back to default."""
    if raw is None or raw.strip() == "":
        return default
    normalized = raw.strip().lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    _warn_invalid_env("flag", raw, default)
    return default


def _int(raw: str | None, default: int) -> int:
    """Parse an int env value; unparseable values fall back to default."""
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        _warn_invalid_env("int", raw, default)
        return default


def _float(raw: str | None, default: float) -> float:
    """Parse a float env value; unparseable values fall back to default."""
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        _warn_invalid_env("float", raw, default)
        return default


def _csv(raw: str | None, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    """Parse a comma-separated list, dropping blanks; empty input uses default."""
    if raw is None or raw.strip() == "":
        return default
    parts = tuple(part.strip() for part in raw.split(",") if part.strip())
    return parts or default


def _bounded_int(
    name: str,
    raw: str | None,
    default: int,
    *,
    minimum: int,
    maximum: int,
) -> int:
    """Parse a bounded int env value, falling back to ``default`` when invalid.

    An unset (``None``) value uses the default silently — that is the normal
    case, not an error. An explicitly empty value, a non-int, or an int outside
    ``[minimum, maximum]`` falls back to the default AND logs a WARN
    (``config_invalid_default``). The return value is always clamped into range,
    so a bad ``default`` can never leak out. Never raises (no fail-fast).
    """
    if raw is None:
        return max(minimum, min(maximum, default))
    text = raw.strip()
    if text == "":
        _warn_invalid_env(name, raw, default)
        return max(minimum, min(maximum, default))
    try:
        value = int(text)
    except (TypeError, ValueError):
        _warn_invalid_env(name, raw, default)
        return max(minimum, min(maximum, default))
    if not (minimum <= value <= maximum):
        _warn_invalid_env(name, raw, default)
        return max(minimum, min(maximum, default))
    return max(minimum, min(maximum, value))


#: Default and valid range for the concurrent-turn limit (R-CONC-01).
DEFAULT_MAX_CONCURRENT_TURNS = 3
MIN_CONCURRENT_TURNS = 1
MAX_CONCURRENT_TURNS_CAP = 8


def normalize_max_concurrent_turns(value: object) -> int:
    """Normalize the concurrent-turn limit from an env string or an int.

    The ONE clamp shared by :mod:`core_config`, ``composition``, ``PromptService``
    and ``engine_capacity`` (R-CONC-01). Default ``3``; a valid value is an int in
    ``[1, 8]``. An unset (``None``) value keeps the default silently; any other
    invalid value (unparseable string, out-of-range int, bool, non-numeric type)
    falls back to the default AND logs a WARN. Never raises (no fail-fast).
    """
    if value is None:
        return DEFAULT_MAX_CONCURRENT_TURNS
    raw = value if isinstance(value, str) else str(value)
    return _bounded_int(
        "API_MAX_CONCURRENT_TURNS",
        raw,
        DEFAULT_MAX_CONCURRENT_TURNS,
        minimum=MIN_CONCURRENT_TURNS,
        maximum=MAX_CONCURRENT_TURNS_CAP,
    )


def normalize_per_client_max_turns(value: object) -> int | None:
    """Normalize the OPTIONAL per-client sub-cap (R-LIMIT-06).

    Unset (``None``) or blank/whitespace means the sub-cap is DISABLED and the
    result is ``None``. A valid value is an int in ``[1, 8]`` (the same bounds as
    the global limit). Symmetric with :func:`normalize_max_concurrent_turns`, any
    other value — ``0``, an out-of-range int, a bool, or an unparseable string —
    is treated as "off" (``None``) and logs a WARN, rather than silently enabling
    a degenerate cap. Never raises (no fail-fast).
    """
    if value is None:
        return None
    if isinstance(value, bool):
        _warn_invalid_env("API_PER_CLIENT_MAX_CONCURRENT_TURNS", value, None)
        return None
    if isinstance(value, int):
        if MIN_CONCURRENT_TURNS <= value <= MAX_CONCURRENT_TURNS_CAP:
            return value
        _warn_invalid_env("API_PER_CLIENT_MAX_CONCURRENT_TURNS", value, None)
        return None
    text = str(value).strip()
    if text == "":
        return None
    try:
        parsed = int(text)
    except (TypeError, ValueError):
        _warn_invalid_env("API_PER_CLIENT_MAX_CONCURRENT_TURNS", value, None)
        return None
    if MIN_CONCURRENT_TURNS <= parsed <= MAX_CONCURRENT_TURNS_CAP:
        return parsed
    _warn_invalid_env("API_PER_CLIENT_MAX_CONCURRENT_TURNS", value, None)
    return None


#: Master switch for the HTTP/SSE API. OFF by default (opt-in).
API_ENABLED = _flag(os.getenv("API_ENABLED", ""))
#: Bind address. Loopback by default; TLS terminates at a reverse proxy.
API_HOST = os.getenv("API_HOST", "127.0.0.1")
#: Bind port.
API_PORT = _int(os.getenv("API_PORT"), 8000)
#: Base URL the HTTP clients (Flet) use to reach ``/v1``. Defaults to the
#: loopback bind address + port; override to point a device at a proxy.
API_BASE_URL = os.getenv("API_BASE_URL", f"http://{API_HOST}:{API_PORT}")
#: CORS allow-list (browser fallback only); empty by default.
API_CORS_ORIGINS = _csv(os.getenv("API_CORS_ORIGINS", ""))
#: Pairing code time-to-live, seconds (D-SPEC-02).
API_PAIRING_TTL = _int(os.getenv("API_PAIRING_TTL"), 300)
#: SQLite path for the device token store.
API_TOKENS_PATH = os.getenv("API_TOKENS_PATH", "data/api_tokens.db")
#: Default path for the API state SQLite database (idempotency + event log).
DEFAULT_API_STATE_DB = "data/api_state.db"
#: Default bounds for durable event-log retention.
DEFAULT_EVENT_LOG_MAX_EVENTS = 512
DEFAULT_EVENT_LOG_TTL_SECONDS = 86400
MIN_EVENT_LOG_MAX_EVENTS = 1
MAX_EVENT_LOG_MAX_EVENTS = 100000
MIN_EVENT_LOG_TTL_SECONDS = 1
MAX_EVENT_LOG_TTL_SECONDS = 31536000
#: Default coalescing window for ``turn.delta`` emission (milliseconds).
DEFAULT_STREAM_DELTA_FLUSH_MS = 50
MIN_STREAM_DELTA_FLUSH_MS = 0
MAX_STREAM_DELTA_FLUSH_MS = 1000
#: Default Flet/APK streaming refresh rate (page updates per second).
DEFAULT_FLET_STREAM_MAX_FPS = 20
MIN_FLET_STREAM_MAX_FPS = 1
MAX_FLET_STREAM_MAX_FPS = 60
#: Default Telegram streaming edit throttle (seconds between bubble edits).
DEFAULT_TELEGRAM_STREAM_EDIT_INTERVAL_S = 1.0
MIN_TELEGRAM_STREAM_EDIT_INTERVAL_S = 0.05
MAX_TELEGRAM_STREAM_EDIT_INTERVAL_S = 30.0


def normalize_state_db_path(raw: str | None) -> str:
    """Normalize ``API_STATE_DB``: unset/blank falls back to the default path."""
    if raw is None:
        return DEFAULT_API_STATE_DB
    text = raw.strip()
    if text == "":
        _warn_invalid_env("API_STATE_DB", raw, DEFAULT_API_STATE_DB)
        return DEFAULT_API_STATE_DB
    return text


def normalize_event_log_max_events(raw: str | None) -> int:
    """Parse ``API_EVENT_LOG_MAX_EVENTS`` (default 512, valid 1..100000)."""
    return _bounded_int(
        "API_EVENT_LOG_MAX_EVENTS",
        raw,
        DEFAULT_EVENT_LOG_MAX_EVENTS,
        minimum=MIN_EVENT_LOG_MAX_EVENTS,
        maximum=MAX_EVENT_LOG_MAX_EVENTS,
    )


def normalize_event_log_ttl_seconds(raw: str | None) -> int:
    """Parse ``API_EVENT_LOG_TTL_SECONDS`` (default 86400, valid 1..31536000)."""
    return _bounded_int(
        "API_EVENT_LOG_TTL_SECONDS",
        raw,
        DEFAULT_EVENT_LOG_TTL_SECONDS,
        minimum=MIN_EVENT_LOG_TTL_SECONDS,
        maximum=MAX_EVENT_LOG_TTL_SECONDS,
    )


def normalize_stream_delta_flush_ms(raw: str | None) -> int:
    """Parse ``API_STREAM_DELTA_FLUSH_MS`` (default 50, valid 0..1000).

    ``0`` means emit each delta immediately (valid, not an error). An empty,
    non-numeric or out-of-range value falls back to the default + WARN.
    """
    return _bounded_int(
        "API_STREAM_DELTA_FLUSH_MS",
        raw,
        DEFAULT_STREAM_DELTA_FLUSH_MS,
        minimum=MIN_STREAM_DELTA_FLUSH_MS,
        maximum=MAX_STREAM_DELTA_FLUSH_MS,
    )


def _bounded_float(
    name: str,
    raw: str | None,
    default: float,
    *,
    minimum: float,
    maximum: float,
) -> float:
    """Parse a bounded float env value, falling back to ``default`` when invalid."""
    fallback = max(minimum, min(maximum, default))
    if raw is None:
        return fallback
    text = raw.strip()
    if text == "":
        _warn_invalid_env(name, raw, default)
        return fallback
    try:
        value = float(text)
    except (TypeError, ValueError):
        _warn_invalid_env(name, raw, default)
        return fallback
    if value != value or value in (float("inf"), float("-inf")):
        _warn_invalid_env(name, raw, default)
        return fallback
    if not (minimum <= value <= maximum):
        _warn_invalid_env(name, raw, default)
        return fallback
    return min(maximum, max(minimum, value))


def normalize_flet_stream_max_fps(raw: str | None) -> int:
    """Parse ``FLET_STREAM_MAX_FPS`` (default 20, valid 1..60)."""
    return _bounded_int(
        "FLET_STREAM_MAX_FPS",
        raw,
        DEFAULT_FLET_STREAM_MAX_FPS,
        minimum=MIN_FLET_STREAM_MAX_FPS,
        maximum=MAX_FLET_STREAM_MAX_FPS,
    )


def normalize_telegram_stream_edit_interval_s(raw: str | None) -> float:
    """Parse ``TELEGRAM_STREAM_EDIT_INTERVAL_S`` (default 1.0, valid 0.05..30.0)."""
    return _bounded_float(
        "TELEGRAM_STREAM_EDIT_INTERVAL_S",
        raw,
        DEFAULT_TELEGRAM_STREAM_EDIT_INTERVAL_S,
        minimum=MIN_TELEGRAM_STREAM_EDIT_INTERVAL_S,
        maximum=MAX_TELEGRAM_STREAM_EDIT_INTERVAL_S,
    )


#: SQLite path for API state (idempotency + durable SSE event log).
API_STATE_DB = normalize_state_db_path(os.getenv("API_STATE_DB"))
#: Coalescing window (ms) for ephemeral ``turn.delta`` emission; 0 = immediate.
API_STREAM_DELTA_FLUSH_MS = normalize_stream_delta_flush_ms(
    os.getenv("API_STREAM_DELTA_FLUSH_MS")
)
#: Maximum durable events retained per conversation.
API_EVENT_LOG_MAX_EVENTS = normalize_event_log_max_events(
    os.getenv("API_EVENT_LOG_MAX_EVENTS")
)
#: Maximum age (seconds) of durable events retained per conversation.
API_EVENT_LOG_TTL_SECONDS = normalize_event_log_ttl_seconds(
    os.getenv("API_EVENT_LOG_TTL_SECONDS")
)
#: Flet/APK streaming refresh rate (page updates per second; default 20).
FLET_STREAM_MAX_FPS = normalize_flet_stream_max_fps(os.getenv("FLET_STREAM_MAX_FPS"))
#: Telegram streaming edit throttle, seconds between bubble edits (default 1.0).
TELEGRAM_STREAM_EDIT_INTERVAL_S = normalize_telegram_stream_edit_interval_s(
    os.getenv("TELEGRAM_STREAM_EDIT_INTERVAL_S")
)
#: SSE heartbeat interval, seconds (D-SPEC-03: 15-25 recommended).
API_SSE_HEARTBEAT = _float(os.getenv("API_SSE_HEARTBEAT"), 20.0)
#: Max simultaneous turns across DISTINCT sessions of one conversation (P2).
#: Default 3, valid range 1-8; invalid/out-of-range values fall back to 3 + WARN.
#: ``server`` uses this limit; ``cli`` is serial (effective 1) regardless.
API_MAX_CONCURRENT_TURNS = normalize_max_concurrent_turns(
    os.getenv("API_MAX_CONCURRENT_TURNS")
)
#: OPTIONAL per-client sub-cap on top of the GLOBAL limit (R-LIMIT-06).
#: Unset/empty = feature OFF (``None``). A valid value is 1-8; an out-of-range or
#: unparseable value is also OFF (``None``) with a WARN (symmetric with the global
#: default rule). When enabled it limits a single client without shrinking the
#: global ceiling.
API_PER_CLIENT_MAX_CONCURRENT_TURNS = normalize_per_client_max_turns(
    os.getenv("API_PER_CLIENT_MAX_CONCURRENT_TURNS")
)
#: Path to the engine-capacity verdict written by ``scripts/engine_validation.py``
#: (R-ENGINE-02). Relative paths resolve against the repository root. A missing
#: file means "not validated": the configured limit stands. An empty value
#: disables the check entirely (the harness never lowers the limit on a SKIP).
API_ENGINE_CAPACITY_PATH = os.getenv(
    "API_ENGINE_CAPACITY_PATH", "data/engine_capacity.json"
).strip()
#: Ring-buffer capacity of discrete events per conversation.
API_SSE_MAX_BUFFER = _int(os.getenv("API_SSE_MAX_BUFFER"), 256)
#: SSE client retry/backoff hint, milliseconds.
API_SSE_RETRY_MS = _int(os.getenv("API_SSE_RETRY_MS"), 3000)
#: Opt-in ``?access_token=`` fallback for browsers; OFF by default (ADR-4).
API_SSE_ALLOW_QUERY_TOKEN = _flag(os.getenv("API_SSE_ALLOW_QUERY_TOKEN", ""))
#: Generic request timeout, seconds.
API_REQUEST_TIMEOUT = _float(os.getenv("API_REQUEST_TIMEOUT"), 30.0)
#: Idempotency window for ``client_msg_id``, seconds (D-SPEC-05).
API_IDEMPOTENCY_WINDOW = _float(os.getenv("API_IDEMPOTENCY_WINDOW"), 600.0)
#: Single-process lock path (G8).
API_LOCK_PATH = os.getenv("API_LOCK_PATH", "sessions.json.lock")
