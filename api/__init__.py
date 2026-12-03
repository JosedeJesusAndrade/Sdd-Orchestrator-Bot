"""HTTP/SSE transport package for the SDD Orchestrator bot.

The API is a thin transport over the frontend-agnostic ``CoreStack``: it owns
serialization, auth and event streaming, never business logic. Importing this
package must not drag in ``flet``/``telegram`` (G7), so it can run headless.
"""

from __future__ import annotations

from api.app import create_app

__all__ = ["create_app"]
