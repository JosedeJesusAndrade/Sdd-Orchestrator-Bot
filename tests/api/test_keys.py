"""Conversation-key derivation for API clients (task 3.1 / R-AUTH-02, R-AUTH-05)."""

from __future__ import annotations

import pytest

from api.keys import mint_conversation_key
from services.conversation import ConversationKey, split_conversation_key


def test_mints_api_namespace() -> None:
    key = mint_conversation_key("4f9a2c1b7e03")
    assert isinstance(key, str)
    assert key == "api:4f9a2c1b7e03"


def test_returns_conversation_key_newtype() -> None:
    key = mint_conversation_key("abc123")
    # NewType is a plain str at runtime; the value must still be the API key.
    assert key == ConversationKey("api:abc123")


def test_split_recovers_prefix_and_client_id() -> None:
    prefix, client_id = split_conversation_key(mint_conversation_key("deadbeef"))
    assert prefix == "api"
    assert client_id == "deadbeef"


def test_distinct_clients_yield_distinct_keys() -> None:
    assert mint_conversation_key("a") != mint_conversation_key("b")


def test_empty_client_id_is_rejected() -> None:
    with pytest.raises(ValueError):
        mint_conversation_key("")
