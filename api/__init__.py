"""HTTP/SSE transport package for the SDD Orchestrator bot.

The API is a thin transport over the frontend-agnostic ``CoreStack``: it owns
serialization, auth and event streaming, never business logic. Importing this
package must not drag in ``flet``/``telegram`` (G7), so it can run headless.

``create_app`` is resolved lazily via :pep:`562` (R-DEP-01): importing
``api.schemas`` or ``gateway.dto`` must not execute ``api.app`` or load
FastAPI/CoreStack/openai. ``from api import create_app`` still works because the
attribute is imported on first access.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from api.app import create_app

__all__ = ["create_app"]


def __getattr__(name: str) -> Any:
    """Resolve ``create_app`` on demand without eagerly importing ``api.app``."""
    if name == "create_app":
        from api.app import create_app

        return create_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted({*globals(), "create_app"})
