"""Runtime mode detection for the shared Flet app (R-CFG-02, R-FLET-09).

The same ``flet_app`` runs as the Android APK (primary product) and as the
dev-only desktop/web workshop. The runtime changes configuration/onboarding
rules (the APK is exchange-only and HTTPS-only; the workshop keeps
``.env``/loopback). Detection is flet-free so it stays unit-testable and usable
from non-UI modules.

Fail-closed rule: an explicit valid ``FLET_APP_RUNTIME`` wins; otherwise a
present/non-empty ``FLET_APP_STORAGE_DATA`` means APK, and its absence means
WORKSHOP. Invalid/blank explicit values are tolerated and fall back to storage
detection.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from enum import StrEnum

from gateway.auth import FLET_APP_STORAGE_DATA_ENV

#: Env var that explicitly selects ``apk`` or ``workshop``.
RUNTIME_ENV = "FLET_APP_RUNTIME"


class FletAppRuntime(StrEnum):
    """Where the shared Flet client is running."""

    APK = "apk"
    WORKSHOP = "workshop"


def detect_runtime(env: Mapping[str, str] | None = None) -> FletAppRuntime:
    """Detect the runtime from explicit override or writable app storage."""
    source = os.environ if env is None else env
    raw = source.get(RUNTIME_ENV)
    if isinstance(raw, str):
        explicit = raw.strip().lower()
        if explicit == FletAppRuntime.APK.value:
            return FletAppRuntime.APK
        if explicit == FletAppRuntime.WORKSHOP.value:
            return FletAppRuntime.WORKSHOP
    storage = source.get(FLET_APP_STORAGE_DATA_ENV)
    if isinstance(storage, str) and storage.strip():
        return FletAppRuntime.APK
    return FletAppRuntime.WORKSHOP


class LifecycleAction(StrEnum):
    """What the shell should do for one OS lifecycle state transition."""

    PAUSE = "pause"
    RESUME = "resume"
    RECONCILE = "reconcile"
    IGNORE = "ignore"


_PAUSE_STATES = frozenset({"PAUSE", "HIDE", "DETACH", "INACTIVE"})
_RESUME_STATES = frozenset({"RESUME"})
_RECONCILE_STATES = frozenset({"SHOW", "RESTART"})


def lifecycle_action(state: object) -> LifecycleAction:
    """Map an OS lifecycle state (string or Flet enum) to a shell action.

    PAUSE/HIDE/DETACH/INACTIVE -> PAUSE (flush cursor + sleep SSE);
    RESUME -> RESUME; SHOW/RESTART -> RECONCILE; anything else -> IGNORE.
    """
    raw = getattr(state, "value", state)
    text = str(raw).strip().upper()
    if "." in text:
        text = text.rsplit(".", 1)[-1]
    if text in _PAUSE_STATES:
        return LifecycleAction.PAUSE
    if text in _RESUME_STATES:
        return LifecycleAction.RESUME
    if text in _RECONCILE_STATES:
        return LifecycleAction.RECONCILE
    return LifecycleAction.IGNORE


__all__ = [
    "RUNTIME_ENV",
    "FletAppRuntime",
    "LifecycleAction",
    "detect_runtime",
    "lifecycle_action",
]
