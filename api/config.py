"""Typed re-export of the ``API_*`` knobs owned by :mod:`core_config`.

``core_config`` is the SINGLE source of truth for raw environment parsing (it
never fails fast). This module wraps those values in a frozen :class:`ApiSettings`
so ``create_app`` and the dependency layer can carry one explicit object instead
of reaching into module globals. Nothing here re-reads ``os.environ``.
"""

from __future__ import annotations

from dataclasses import dataclass

import core_config

# Raw constants, typed exactly as ``core_config`` typed them. These are part of
# the public surface so future routers/adapter modules can import them from the
# API package without depending on the config module's internals.
API_ENABLED: bool = core_config.API_ENABLED
API_HOST: str = core_config.API_HOST
API_PORT: int = core_config.API_PORT
API_CORS_ORIGINS: tuple[str, ...] = core_config.API_CORS_ORIGINS
API_PAIRING_TTL: int = core_config.API_PAIRING_TTL
API_TOKENS_PATH: str = core_config.API_TOKENS_PATH
API_STATE_DB: str = core_config.API_STATE_DB
API_STREAM_DELTA_FLUSH_MS: int = core_config.API_STREAM_DELTA_FLUSH_MS
API_EVENT_LOG_MAX_EVENTS: int = core_config.API_EVENT_LOG_MAX_EVENTS
API_EVENT_LOG_TTL_SECONDS: int = core_config.API_EVENT_LOG_TTL_SECONDS
API_SSE_HEARTBEAT: float = core_config.API_SSE_HEARTBEAT
API_SSE_MAX_BUFFER: int = core_config.API_SSE_MAX_BUFFER
API_SSE_RETRY_MS: int = core_config.API_SSE_RETRY_MS
API_SSE_ALLOW_QUERY_TOKEN: bool = core_config.API_SSE_ALLOW_QUERY_TOKEN
API_MAX_CONCURRENT_TURNS: int = core_config.API_MAX_CONCURRENT_TURNS
API_REQUEST_TIMEOUT: float = core_config.API_REQUEST_TIMEOUT
API_IDEMPOTENCY_WINDOW: float = core_config.API_IDEMPOTENCY_WINDOW
API_LOCK_PATH: str = core_config.API_LOCK_PATH


@dataclass(frozen=True)
class ApiSettings:
    """Immutable snapshot of the API configuration for ``create_app``."""

    enabled: bool
    host: str
    port: int
    cors_origins: tuple[str, ...]
    pairing_ttl: int
    tokens_path: str
    state_db_path: str
    stream_delta_flush_ms: int
    event_log_max_events: int
    event_log_ttl_seconds: int
    sse_heartbeat: float
    sse_max_buffer: int
    sse_retry_ms: int
    sse_allow_query_token: bool
    request_timeout: float
    idempotency_window: float
    lock_path: str

    @classmethod
    def from_config(cls) -> ApiSettings:
        """Build settings from the typed module constants (import-time values)."""
        return cls(
            enabled=API_ENABLED,
            host=API_HOST,
            port=API_PORT,
            cors_origins=API_CORS_ORIGINS,
            pairing_ttl=API_PAIRING_TTL,
            tokens_path=API_TOKENS_PATH,
            state_db_path=API_STATE_DB,
            stream_delta_flush_ms=API_STREAM_DELTA_FLUSH_MS,
            event_log_max_events=API_EVENT_LOG_MAX_EVENTS,
            event_log_ttl_seconds=API_EVENT_LOG_TTL_SECONDS,
            sse_heartbeat=API_SSE_HEARTBEAT,
            sse_max_buffer=API_SSE_MAX_BUFFER,
            sse_retry_ms=API_SSE_RETRY_MS,
            sse_allow_query_token=API_SSE_ALLOW_QUERY_TOKEN,
            request_timeout=API_REQUEST_TIMEOUT,
            idempotency_window=API_IDEMPOTENCY_WINDOW,
            lock_path=API_LOCK_PATH,
        )
