"""Source-level guard: the Flet API path never arms the abort-on-disconnect guard.

Flet is now a pure ``/v1`` client (R-FLET-05). The historical 45 s
``DisconnectGuard`` that aborted in-flight turns is gone from this path: a
disconnect is a transport event and the SSE pump reconnects instead.
"""

from __future__ import annotations

from pathlib import Path

_MAIN = Path(__file__).resolve().parent.parent / "flet_app" / "main.py"

_FORBIDDEN = (
    "DisconnectGuard",
    "abort_on_disconnect",
    "_schedule_disconnect_guard",
    "_schedule_close_guard",
)


def _source() -> str:
    return _MAIN.read_text(encoding="utf-8")


def test_main_does_not_reference_the_abort_guard() -> None:
    source = _source()
    offenders = [token for token in _FORBIDDEN if token in source]
    assert offenders == [], f"flet_app/main.py still references {offenders}"


def test_main_starts_the_sse_pump() -> None:
    source = _source()
    assert "FletEventPump" in source
    assert "pump.run" in source


def test_main_keeps_the_resilience_module_abort_free_in_this_path() -> None:
    # ``DisconnectGuard`` may still exist as a utility, but main must not use it.
    assert "DisconnectGuard(" not in _source()
