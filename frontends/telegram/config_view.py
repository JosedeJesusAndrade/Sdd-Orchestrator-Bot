"""Telegram copy for settings failures (``/config``), kept out of the handler.

The handler depends on the gateway, not on ``services.*``. When a ``set`` is
rejected the gateway raises a typed ``GatewayError`` that carries the original
core exception on ``.original``; this view maps that to the exact copy the user
saw before P2 (F3), without the handler importing the core types.
"""

from __future__ import annotations

from typing import Any

from services.settings_service import (
    InvalidProviderError,
    InvalidSettingValueError,
    InvalidWorkdirError,
    UnknownSettingError,
)


def describe_setting_error(error: Exception, setting: str, strings: Any) -> str:
    """Render the specific ``/config`` copy for a rejected ``set``."""
    original = getattr(error, "original", None)
    if isinstance(original, UnknownSettingError):
        return str(strings.CONFIG_UNKNOWN_KEY.format(key=setting))
    if isinstance(original, InvalidWorkdirError):
        kind = original.kind
        if kind is None:
            return str(strings.CONFIG_INVALID_WORKDIR)
        copy: dict[Any, str] = strings.CONFIG_WORKDIR_FAILURE_COPY
        return copy.get(kind, str(strings.CONFIG_INVALID_WORKDIR))
    if isinstance(original, InvalidProviderError):
        return str(strings.CONFIG_INVALID_PROVIDER.format(value=original.provider))
    if isinstance(original, InvalidSettingValueError):
        return str(strings.CONFIG_INVALID_TIMEOUT)
    detail = getattr(error, "detail", "") or str(error)
    return str(detail)


__all__ = ["describe_setting_error"]
