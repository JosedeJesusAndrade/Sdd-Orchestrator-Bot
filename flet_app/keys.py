"""Shared Flet UI conversation-key minting (APK + dev workshop).

The single-user shared Flet app (APK + workshop) mints the STABLE ``flet:local``
legacy key — never a random UUID. Real API/APK identities come from the bearer
token as ``api:{client_id}``; this key stays as the local controller key and
legacy migration bucket. Persistence continuity across launches depends on the
key not changing.
"""

from __future__ import annotations

from services.conversation import ConversationKey, make_conversation_key

PREFIX = "flet"

#: Default local name for the single-user shared Flet conversation (APK + workshop).
DEFAULT_FLET_CONVERSATION = "local"


def flet_key(name: str = DEFAULT_FLET_CONVERSATION) -> ConversationKey:
    """Mint the opaque conversation key for the Flet app."""
    return make_conversation_key(PREFIX, name)
