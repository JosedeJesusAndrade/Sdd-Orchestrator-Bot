"""Characterization: OpenCodeServerClient v2 wire parsing edge cases.

Complements ``test_opencode_server_client.py`` with malformed/optional wire
shapes that the v2 transport must keep mapping to the same semantic contract:
permission defaults/filtering + missing-id error, non-object response
validation, reply acceptance rule, active-map parsing, invalid model guard,
and tolerant SSE frame dropping.

MockTransport only; no live server or network.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable

import httpx
import pytest

from services.opencode_server.client import OpenCodeServerClient
from services.opencode_server.errors import OpenCodeUnavailableError
from services.permissions import PermissionRequest

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
async def make_client() -> AsyncIterator[Callable[..., OpenCodeServerClient]]:
    created: list[OpenCodeServerClient] = []

    def factory(handler: Handler) -> OpenCodeServerClient:
        client = OpenCodeServerClient(
            "http://127.0.0.1:4096",
            "secret",
            r"C:\project\demo",
            transport=httpx.MockTransport(handler),
        )
        created.append(client)
        return client

    yield factory
    for client in created:
        await client.close()


async def test_permission_parse_optional_defaults_and_non_string_filtering(
    make_client: Callable[..., OpenCodeServerClient],
) -> None:
    raw = {
        "location": {"directory": "C:/project/demo"},
        "data": [
            "noise",
            {"id": "per_min"},
            {
                "id": "per_mixed",
                "sessionID": "ses_1",
                "action": "edit",
                "resources": ["*.py", 42, None],
                "save": "not-a-list",
                "metadata": "not-a-dict",
                "source": "not-a-dict",
            },
        ],
    }
    client = make_client(lambda _request: httpx.Response(200, json=raw))

    requests = await client.list_permissions()

    assert requests == [
        PermissionRequest(
            id="per_min",
            session_id="",
            permission="",
            patterns=(),
            metadata={},
            always=(),
            message_id=None,
            call_id=None,
            message=None,
        ),
        PermissionRequest(
            id="per_mixed",
            session_id="ses_1",
            permission="edit",
            patterns=("*.py",),
            metadata={},
            always=(),
            message_id=None,
            call_id=None,
            message=None,
        ),
    ]


async def test_permission_missing_id_raises_unavailable(
    make_client: Callable[..., OpenCodeServerClient],
) -> None:
    client = make_client(
        lambda _request: httpx.Response(200, json={"data": [{"sessionID": "ses_1"}]})
    )

    with pytest.raises(OpenCodeUnavailableError, match="sin id"):
        await client.list_permissions()


async def test_get_messages_rejects_non_list_and_non_object_items(
    make_client: Callable[..., OpenCodeServerClient],
) -> None:
    non_list = make_client(lambda _request: httpx.Response(200, json={"data": {}}))
    with pytest.raises(OpenCodeUnavailableError):
        await non_list.get_messages("ses_1")

    scalar_item = make_client(
        lambda _request: httpx.Response(200, json={"data": ["not-an-object"]})
    )
    with pytest.raises(OpenCodeUnavailableError):
        await scalar_item.get_messages("ses_1")


async def test_create_session_and_list_providers_reject_invalid_payloads(
    make_client: Callable[..., OpenCodeServerClient],
) -> None:
    payloads: tuple[object, ...] = (
        {},
        {"data": {}},
        {"data": {"id": ""}},
        {"data": {"id": 123}},
    )
    for payload in payloads:
        client = make_client(lambda _request, body=payload: httpx.Response(200, json=body))
        with pytest.raises(OpenCodeUnavailableError):
            await client.create_session("x")

    array_payload = make_client(lambda _request: httpx.Response(200, json=[]))
    with pytest.raises(OpenCodeUnavailableError):
        await array_payload.list_providers()


async def test_reply_permission_acceptance_rule_and_omitted_message(
    make_client: Callable[..., OpenCodeServerClient],
) -> None:
    captured: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return httpx.Response(204)

    client = make_client(handler)

    assert await client.reply_permission("per_1", "once", session_id="ses_1") is True
    assert captured[-1] == {"decision": "once"}

    non_bool = make_client(lambda _request: httpx.Response(200, json={"ok": True}))
    assert await non_bool.reply_permission("per_1", "once", session_id="ses_1") is False

    accepted_json = make_client(lambda _request: httpx.Response(200, json=True))
    assert await accepted_json.reply_permission("per_1", "once", session_id="ses_1") is True


async def test_get_session_status_entry_parsing_variants(
    make_client: Callable[..., OpenCodeServerClient],
) -> None:
    status_map = {
        "data": {
            "ses_running": {"type": "running"},
            "ses_retry": {"type": "retry"},
            "ses_empty": {"type": ""},
            "ses_scalar": "busy",
            "ses_nonstring": {"type": 5},
        }
    }
    client = make_client(lambda _request: httpx.Response(200, json=status_map))

    assert await client.get_session_status("ses_running") == "busy"
    assert await client.get_session_status("ses_retry") is None
    assert await client.get_session_status("ses_empty") is None
    assert await client.get_session_status("ses_scalar") is None
    assert await client.get_session_status("ses_nonstring") is None
    assert await client.get_session_status("ses_absent") == "idle"


async def test_send_prompt_invalid_model_forms_never_reach_transport(
    make_client: Callable[..., OpenCodeServerClient],
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("transport must not be called")

    client = make_client(handler)
    for model in ("", "/model", "provider/", "/"):
        with pytest.raises(ValueError):
            await client.send_prompt("ses_1", "x", model=model)


async def test_stream_events_drops_malformed_and_typeless_frames(
    make_client: Callable[..., OpenCodeServerClient],
) -> None:
    body = (
        "data: not-json\n\n"
        "data: [1, 2]\n\n"
        'data: {"id":"e1","data":{}}\n\n'
        'data: {"id":"e3","type":"server.connected","data":{}}\n\n'
        'data: {"id":"e2","type":"session.idle","data":{"sessionID":"ses_1"}}\n\n'
    )
    client = make_client(
        lambda _request: httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=body,
        )
    )

    events = [event async for event in client.stream_events()]

    assert events == [
        {
            "id": "e2",
            "type": "session.idle",
            "session_id": "ses_1",
            "data": {"sessionID": "ses_1"},
        }
    ]
