"""Characterization: v2 message history -> neutral records -> bot messages.

Pins ``services.opencode_v2.messages.normalize_messages_payload`` (v2
``{data, cursor}`` union) consumed by ``_messages_from_server`` and
``PromptService.load_server_history``: visible user/assistant text only, order
preserved, blank/reasoning/tool/system/idle/synthetic dropped, ``"\\n\\n"``
join, ms timestamps and ids preserved.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from services.agent_sessions import Message, MessagePart
from services.effective_workdir import WorkdirResolution, WorkdirSource
from services.opencode_v2.messages import MessagePayloadError, normalize_messages_payload
from services.prompt_service import PromptService, _messages_from_server
from services.session_store import SessionInfo
from tests.characterization_fixtures import (
    V2_MESSAGE_PAYLOAD,
    V2_SESSION_ID,
    V2_WORKDIR,
)
from tests.conversation_keys import conv


def _session(real_id: str | None = V2_SESSION_ID) -> SessionInfo:
    return SessionInfo(
        name="default",
        real_id=real_id,
        title="default",
        created="",
        last_used=None,
        prompt_count=0,
    )


class _Store:
    def __init__(self, session: SessionInfo | None) -> None:
        self._session = session

    async def get_session(self, conversation_id: Any, name: str) -> SessionInfo | None:
        if self._session is not None and self._session.name == name:
            return self._session
        return None


class _Workdir:
    async def resolve_for(self, conversation_id: Any, session_name: str) -> WorkdirResolution:
        return WorkdirResolution(
            path=Path(V2_WORKDIR),
            source=WorkdirSource.ACTIVE_SESSION,
            mismatch=False,
        )


class _Client:
    """Semantic client double returning the v2-normalized neutral records."""

    def __init__(self, payload: dict[str, Any] | None = None) -> None:
        self.payload = payload if payload is not None else V2_MESSAGE_PAYLOAD
        self.calls: list[dict[str, Any]] = []

    async def get_messages(
        self,
        session_id: str,
        limit: int = 50,
        *,
        directory: Any = None,
    ) -> list[dict[str, Any]]:
        self.calls.append({"session_id": session_id, "limit": limit, "directory": directory})
        return normalize_messages_payload(self.payload)


def _service(store: _Store, client: _Client | None) -> PromptService:
    return PromptService(
        session_store=store,  # type: ignore[arg-type]
        provider_factory=object(),  # type: ignore[arg-type]
        effective_workdir=_Workdir(),  # type: ignore[arg-type]
        server_client=client,  # type: ignore[arg-type]
    )


def test_v2_message_union_maps_only_visible_text_in_order_and_joins() -> None:
    records = normalize_messages_payload(V2_MESSAGE_PAYLOAD)

    assert [record["info"]["id"] for record in records] == [
        "msg_u1",
        "msg_a1",
        "msg_u2",
        "msg_a3",
    ]
    assert [record["info"]["role"] for record in records] == [
        "user",
        "assistant",
        "user",
        "assistant",
    ]
    assert records[1]["parts"] == [
        {"type": "text", "text": "Uno"},
        {"type": "text", "text": "Dos"},
    ]
    assert [record["info"]["time"]["created"] for record in records] == [
        1_700_000_001_000,
        1_700_000_002_000,
        1_700_000_005_000,
        0,
    ]

    messages = _messages_from_server(records)

    assert messages == [
        Message(
            id="msg_u1",
            role="user",
            text="Pregunta",
            timestamp=1_700_000_001_000,
            parts=(MessagePart(type="text", text="Pregunta"),),
        ),
        Message(
            id="msg_a1",
            role="assistant",
            text="Uno\n\nDos",
            timestamp=1_700_000_002_000,
            parts=(
                MessagePart(type="text", text="Uno"),
                MessagePart(type="text", text="Dos"),
            ),
        ),
        Message(
            id="msg_u2",
            role="user",
            text="Seguimiento",
            timestamp=1_700_000_005_000,
            parts=(MessagePart(type="text", text="Seguimiento"),),
        ),
        Message(
            id="msg_a3",
            role="assistant",
            text="Final",
            timestamp=0,
            parts=(MessagePart(type="text", text="Final"),),
        ),
    ]
    assert "cadena de pensamiento privada" not in "".join(m.text for m in messages)
    assert "ruido" not in "".join(m.text for m in messages)
    assert all("solo razono" not in m.text for m in messages)


def test_v2_normalizer_skips_blanks_non_visible_and_bad_types() -> None:
    payload = {
        "data": [
            {"id": "u_blank", "type": "user", "time": {"created": 1}, "text": "   "},
            {
                "id": "a_reasoning",
                "type": "assistant",
                "time": {"created": 2},
                "content": [{"type": "reasoning", "text": "privado"}],
            },
            {
                "id": "a_mixed",
                "type": "assistant",
                "time": {"created": 3},
                "content": [
                    {"type": "reasoning", "text": "privado"},
                    {"type": "tool", "name": "bash", "text": "ruido"},
                    {"type": "text", "text": "Visible"},
                    {"type": "text", "text": ""},
                    {"type": "text", "text": "   "},
                    {"type": "text", "text": "Dos"},
                ],
            },
            {"id": "sys", "type": "system", "text": "no"},
            {"id": "idle", "type": "idle", "text": "no"},
            {"id": "u_bad_time", "type": "user", "time": {"created": True}, "text": "Ok"},
            {"id": "a_bad_content", "type": "assistant", "content": "bad"},
        ],
        "cursor": {"previous": None, "next": None},
    }

    records = normalize_messages_payload(payload)

    assert [record["info"]["id"] for record in records] == ["a_mixed", "u_bad_time"]
    assert records[0]["parts"] == [
        {"type": "text", "text": "Visible"},
        {"type": "text", "text": "Dos"},
    ]
    assert records[1]["info"]["time"]["created"] == 0
    messages = _messages_from_server(records)
    assert [message.text for message in messages] == ["Visible\n\nDos", "Ok"]


def test_v2_normalizer_rejects_malformed_envelopes_and_accepts_empty() -> None:
    malformed: tuple[object, ...] = (
        None,
        [],
        {},
        {"data": {}},
        {"data": "x"},
        {"data": ["no-dict"]},
    )
    for payload in malformed:
        with pytest.raises(MessagePayloadError):
            normalize_messages_payload(payload)

    assert normalize_messages_payload({"data": [], "cursor": None}) == []


async def test_load_server_history_uses_v2_normalized_records_and_forwards_args() -> None:
    client = _Client(V2_MESSAGE_PAYLOAD)
    service = _service(_Store(_session()), client)

    messages = await service.load_server_history(conv(1), "default", limit=7)

    assert messages == _messages_from_server(normalize_messages_payload(V2_MESSAGE_PAYLOAD))
    assert [message.text for message in messages] == [
        "Pregunta",
        "Uno\n\nDos",
        "Seguimiento",
        "Final",
    ]
    assert client.calls == [
        {
            "session_id": V2_SESSION_ID,
            "limit": 7,
            "directory": str(Path(V2_WORKDIR)),
        }
    ]


async def test_load_server_history_missing_client_draft_unknown_and_errors() -> None:
    assert await _service(_Store(_session()), None).load_server_history(conv(1), "default") is None

    client = _Client()
    assert (
        await _service(_Store(_session(None)), client).load_server_history(conv(1), "default") == []
    )
    assert await _service(_Store(None), client).load_server_history(conv(1), "default") == []
    assert client.calls == []

    class _FailingClient:
        async def get_messages(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            raise RuntimeError("transport down")

    failing = _service(_Store(_session()), _FailingClient())  # type: ignore[arg-type]
    assert await failing.load_server_history(conv(1), "default") is None
