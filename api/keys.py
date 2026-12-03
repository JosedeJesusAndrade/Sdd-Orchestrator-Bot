"""Conversation-key derivation for API clients (tasks 3.1 / R-AUTH-02, R-AUTH-05).

Every authenticated device gets its own namespaced conversation key
``api:{client_id}`` via the core helper, so two tokens never share conversation
state (D-SPEC-07). This module is the single place that mints the ``api:``
namespace; routers and the auth dependency import it instead of hard-coding the
string.
"""

from __future__ import annotations

from services.conversation import ConversationKey, make_conversation_key

#: Namespace prefix for API-originated conversation keys.
API_KEY_PREFIX = "api"


def mint_conversation_key(client_id: str) -> ConversationKey:
    """Return ``api:{client_id}`` as the core's :class:`ConversationKey`.

    Raises:
        ValueError: If ``client_id`` is empty (propagated from the core helper).
    """
    return make_conversation_key(API_KEY_PREFIX, client_id)
