"""Shared edge validators for router path parameters (O5).

The rule itself lives in the core (``is_valid_real_id``); this module only wraps
it with the transport's failure type so routers stop copying the same
check-then-raise block.
"""

from __future__ import annotations

from services.agent_sessions import InvalidSessionIdError, is_valid_real_id


def require_valid_real_id(real_id: str) -> None:
    """Reject a malformed OpenCode id at the edge (``404`` before the service)."""
    if not is_valid_real_id(real_id):
        raise InvalidSessionIdError(real_id)
