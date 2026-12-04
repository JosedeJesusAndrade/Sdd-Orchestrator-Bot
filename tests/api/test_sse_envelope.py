"""Event envelope shape and wire framing (task 2.1 / R-SSE-02, R-SSE-08)."""

from __future__ import annotations

import json

from api.sse import PROTOCOL_VERSION, EventEnvelope


def _envelope() -> EventEnvelope:
    return EventEnvelope(
        v=PROTOCOL_VERSION,
        type="turn.progress",
        event_id=7,
        conversation="api:abc123",
        turn_id="t-1",
        session_id="ses_1",
        session_name="chat-1",
        ts="2026-12-01T17:04:11.512Z",
        payload={"text": "procesando", "coalesced": True},
    )


def test_envelope_fields() -> None:
    event = _envelope()
    assert event.v == 1
    assert event.type == "turn.progress"
    assert event.event_id == 7
    assert event.conversation == "api:abc123"
    assert event.turn_id == "t-1"
    assert event.session_id == "ses_1"
    assert event.session_name == "chat-1"
    assert event.ts == "2026-12-01T17:04:11.512Z"
    assert event.payload == {"text": "procesando", "coalesced": True}


def test_to_dict_has_exact_keys() -> None:
    data = _envelope().to_dict()
    assert list(data) == [
        "v",
        "type",
        "event_id",
        "conversation",
        "turn_id",
        "session_id",
        "session_name",
        "ts",
        "payload",
    ]


def test_to_json_round_trips_compactly() -> None:
    event = _envelope()
    encoded = event.to_json()
    assert " " not in encoded
    assert json.loads(encoded) == event.to_dict()


def test_to_wire_emits_id_event_data_frame() -> None:
    frame = _envelope().to_wire()
    assert frame.endswith("\n\n")
    lines = frame.strip().splitlines()
    assert lines[0] == "id: 7"
    assert lines[1] == "event: turn.progress"
    assert lines[2].startswith('data: {"v":1,"type":"turn.progress"')
    payload = json.loads(lines[2][len("data: ") :])
    assert payload["event_id"] == 7
