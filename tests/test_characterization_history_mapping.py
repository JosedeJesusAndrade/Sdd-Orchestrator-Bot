"""Characterization: OpenCode server history -> bot ``Message`` list.

Pins the bot-visible mapping used by ``PromptService.load_server_history``
(and the v1 wire shape it consumes): only user/assistant visible text, order
preserved, multiple text parts joined with a blank line, reasoning/tool parts
dropped, epoch-ms timestamps kept verbatim (missing -> 0), and limit/workdir
forwarded to the transport.

Baseline: v1 ``GET /session/{id}/message`` returns a bare array of
``{info, parts}`` (see ``tests/characterization_fixtures.py``). The v2
migration should keep these domain outputs stable while adding a v2 fixture.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from services.agent_sessions import Message, MessagePart
from services.effective_workdir import WorkdirResolution, WorkdirSource
from services.prompt_service import PromptService, _messages_from_server
from services.session_store import SessionInfo
from tests.characterization_fixtures import V1_MESSAGE_PAYLOAD, V1_SESSION_ID, V1_WORKDIR
from tests.conversation_keys import conv


def _session(real_id: str | None = V1_SESSION_ID) -> SessionInfo:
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
    def __init__(self, path: str = V1_WORKDIR) -> None:
        self._path = Path(path)

    async def resolve_for(self, conversation_id: Any, session_name: str) -> WorkdirResolution:
        return WorkdirResolution(
            path=self._path,
            source=WorkdirSource.ACTIVE_SESSION,
            mismatch=False,
        )


class _Client:
    def __init__(
        self,
        messages: list[dict[str, Any]] | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self.messages = list(messages or [])
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def get_messages(
        self,
        session_id: str,
        limit: int = 50,
        *,
        directory: Any = None,
    ) -> list[dict[str, Any]]:
        self.calls.append({"session_id": session_id, "limit": limit, "directory": directory})
        if self.error is not None:
            raise self.error
        return self.messages


def _service(
    store: _Store,
    client: _Client | None,
) -> PromptService:
    return PromptService(
        session_store=store,  # type: ignore[arg-type]
        provider_factory=object(),  # type: ignore[arg-type]
        effective_workdir=_Workdir(),  # type: ignore[arg-type]
        server_client=client,  # type: ignore[arg-type]
    )


def test_v1_message_payload_maps_only_visible_text_in_order() -> None:
    messages = _messages_from_server(V1_MESSAGE_PAYLOAD)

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


def test_message_mapping_tolerates_malformed_items_and_parts() -> None:
    raw: list[dict[str, Any]] = [
        {"parts": [{"type": "text", "text": "sin info"}]},
        {"info": {"role": ""}, "parts": [{"type": "text", "text": "sin rol"}]},
        {"info": {"role": "assistant", "id": 123, "time": {"created": "100"}}, "parts": "bad"},
        {
            "info": {"role": "assistant", "id": "msg_ok", "time": {"created": "100"}},
            "parts": [
                None,
                {"type": "tool", "text": "ruido"},
                {"type": "text", "text": "Visible"},
                {"type": "text", "text": ""},
            ],
        },
    ]

    messages = _messages_from_server(raw)

    assert messages == [
        Message(
            id="msg_ok",
            role="assistant",
            text="Visible",
            timestamp=0,
            parts=(MessagePart(type="text", text="Visible"),),
        )
    ]


async def test_load_server_history_forwards_workdir_limit_and_maps() -> None:
    client = _Client(V1_MESSAGE_PAYLOAD)
    service = _service(_Store(_session()), client)

    messages = await service.load_server_history(conv(1), "default", limit=7)

    assert messages == _messages_from_server(V1_MESSAGE_PAYLOAD)
    assert client.calls == [
        {
            "session_id": V1_SESSION_ID,
            "limit": 7,
            "directory": str(Path(V1_WORKDIR)),
        }
    ]


async def test_load_server_history_unavailable_draft_and_transport_failure() -> None:
    # No server client -> "not available".
    assert await _service(_Store(_session()), None).load_server_history(conv(1), "default") is None

    # A draft (no real id) returns [] without touching the transport.
    client = _Client(V1_MESSAGE_PAYLOAD)
    assert (
        await _service(_Store(_session(None)), client).load_server_history(conv(1), "default") == []
    )
    assert client.calls == []

    # Unknown session -> [] (resolved through the store, never queried).
    assert await _service(_Store(None), client).load_server_history(conv(1), "default") == []
    assert client.calls == []

    # Transport failure -> None (caller renders best-effort, never crashes).
    failing = _Client(error=RuntimeError("server caido"))
    assert (
        await _service(_Store(_session()), failing).load_server_history(conv(1), "default") is None
    )
