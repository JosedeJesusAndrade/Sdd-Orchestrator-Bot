"""Characterization: pure v2 ``/api/info`` classification and SSE parsing.

P1 covers the I/O-free seams in ``services.opencode_v2.server_info`` and
``services.opencode_v2.events``: version guard, HTML/non-JSON rejection, flat
and envelope frame tolerance, noise filtering and SSE line framing.
"""

from __future__ import annotations

import json

from services.opencode_v2.events import (
    SSEFrameParser,
    event_session_id,
    normalize_event,
)
from services.opencode_v2.server_info import (
    parse_version,
    probe_payload,
    probe_response,
    probe_text,
)
from tests.characterization_fixtures import (
    V2_SSE_DELTA_EVENT,
    V2_SSE_ENVELOPE_FRAME,
    V2_SSE_FLAT_FRAME,
    V2_SSE_HEARTBEAT_FRAME,
    V2_SSE_SERVER_CONNECTED_FRAME,
    V2_SSE_STRING_DATA_FRAME,
)


def test_parse_version_accepts_semver_forms_and_rejects_garbage() -> None:
    assert parse_version("2.6.6") == (2, 6, 6)
    assert parse_version("v2.6.6") == (2, 6, 6)
    assert parse_version("1.19.1") == (1, 19, 1)
    assert parse_version("2.6.6-beta.1") == (2, 6, 6)
    assert parse_version("2.6") == (2, 6, 0)
    assert parse_version("2") == (2, 0, 0)
    for value in ("", "   ", "banana", "2.x.6", None, 2, True, False):
        assert parse_version(value) is None


def test_probe_payload_accepts_only_v2_json() -> None:
    ok = probe_payload({"version": "2.6.6"})
    assert ok.ok is True
    assert ok.reason == "ok"
    assert ok.version == "2.6.6"

    old = probe_payload({"version": "1.19.1"})
    assert old.ok is False
    assert old.reason == "unsupported_version"
    assert old.version == "1.19.1"

    for payload in ({}, {"version": ""}, {"version": 3}, {"version": "banana"}):
        probe = probe_payload(payload)
        assert probe.ok is False
        assert probe.reason == "invalid_json"

    non_object = probe_payload(["2.6.6"])
    assert non_object.ok is False
    assert non_object.reason == "invalid_json"


def test_probe_text_classifies_html_and_non_json() -> None:
    assert probe_text('{"version":"2.6.6"}').ok is True

    html = probe_text("  <!doctype html><html>OpenCode</html>")
    assert html.ok is False
    assert html.reason == "html"

    not_json = probe_text("not json at all")
    assert not_json.ok is False
    assert not_json.reason == "invalid_json"

    empty = probe_text("   ")
    assert empty.ok is False
    assert empty.reason == "invalid_json"


def test_probe_response_maps_status_and_content_type() -> None:
    unauthorized = probe_response(status_code=401)
    assert unauthorized.ok is False
    assert unauthorized.reason == "unauthorized"

    http_error = probe_response(status_code=500, body="boom")
    assert http_error.ok is False
    assert http_error.reason == "http_error"

    html_type = probe_response(
        status_code=200,
        body="<html>no</html>",
        content_type="text/html; charset=utf-8",
    )
    assert html_type.ok is False
    assert html_type.reason == "html"

    ok = probe_response(
        status_code=200,
        body='{"version":"2.6.6"}',
        content_type="application/json",
    )
    assert ok.ok is True
    assert ok.reason == "ok"


def test_normalize_event_tolerates_flat_and_envelope_frames() -> None:
    flat = normalize_event(json.dumps(V2_SSE_DELTA_EVENT))
    assert flat == {
        "id": "evt_text_delta",
        "type": "session.text.delta",
        "session_id": "ses_char0000000000000001",
        "data": V2_SSE_DELTA_EVENT["data"],
    }

    envelope_object = normalize_event(
        {"id": "evt_env", "event": "session.text.delta", "data": V2_SSE_DELTA_EVENT["data"]}
    )
    assert envelope_object is not None
    assert envelope_object["id"] == "evt_env"
    assert envelope_object["type"] == "session.text.delta"
    assert envelope_object["session_id"] == "ses_char0000000000000001"
    assert envelope_object["data"] == V2_SSE_DELTA_EVENT["data"]

    envelope_string = normalize_event(
        {
            "id": "evt_str",
            "event": "session.text.delta",
            "data": json.dumps(V2_SSE_DELTA_EVENT["data"]),
        }
    )
    assert envelope_string is not None
    assert envelope_string["data"] == V2_SSE_DELTA_EVENT["data"]

    named = normalize_event(
        {"id": "evt_named", "data": {"sessionID": "ses_1", "text": "ok"}},
        event_name="session.text.ended",
    )
    assert named is not None
    assert named["type"] == "session.text.ended"
    assert named["session_id"] == "ses_1"


def test_normalize_event_drops_malformed_noise_and_typeless_frames() -> None:
    assert normalize_event("not-json") is None
    assert normalize_event("[1, 2]") is None
    assert normalize_event({"id": "e1", "data": {}}) is None
    for noise in (
        "server.connected",
        "server.heartbeat",
        "plugin.added",
        "catalog.updated",
        "reference.updated",
        "integration.updated",
        "credential.updated",
        "models-dev.updated",
    ):
        assert normalize_event({"id": "e", "type": noise, "data": {}}) is None

    unknown = normalize_event({"id": "e2", "type": "session.custom", "data": {}})
    assert unknown == {
        "id": "e2",
        "type": "session.custom",
        "session_id": None,
        "data": {},
    }


def test_event_session_id_extracts_only_non_empty_strings() -> None:
    assert event_session_id({"sessionID": "ses_1"}) == "ses_1"
    assert event_session_id({"sessionID": ""}) is None
    assert event_session_id({"sessionID": 123}) is None
    assert event_session_id({}) is None


def test_sse_fixture_frames_parse_to_the_same_delta_event() -> None:
    parser = SSEFrameParser()
    frames = []
    for text in (V2_SSE_FLAT_FRAME, V2_SSE_ENVELOPE_FRAME, V2_SSE_STRING_DATA_FRAME):
        parser = SSEFrameParser()
        for line in text.splitlines():
            frame = parser.feed_line(line)
            if frame is not None:
                frames.append(frame)
    events = [normalize_event(frame.data, event_name=frame.event) for frame in frames]
    assert all(event is not None for event in events)
    assert [event["type"] for event in events if event is not None] == [
        "session.text.delta",
        "session.text.delta",
        "session.text.delta",
    ]
    assert [event["data"] for event in events if event is not None] == [
        V2_SSE_DELTA_EVENT["data"],
        V2_SSE_DELTA_EVENT["data"],
        V2_SSE_DELTA_EVENT["data"],
    ]

    noise_parser = SSEFrameParser()
    noise_events = []
    for line in (V2_SSE_HEARTBEAT_FRAME + V2_SSE_SERVER_CONNECTED_FRAME).splitlines():
        frame = noise_parser.feed_line(line)
        if frame is not None:
            event = normalize_event(frame.data, event_name=frame.event)
            if event is not None:
                noise_events.append(event)
    assert noise_events == []


def test_sse_parser_joins_multiline_data_and_flushes_on_eof() -> None:
    parser = SSEFrameParser()
    assert parser.feed_line(": heartbeat") is None
    assert parser.feed_line("id: 123") is None
    assert parser.feed_line("retry: 5000") is None
    assert parser.feed_line("event: session.idle") is None
    assert parser.feed_line('data: {"id":"e1",') is None
    assert parser.feed_line('data: "type":"session.idle","data":{}}') is None
    frame = parser.feed_line("")
    assert frame is not None
    assert frame.event == "session.idle"
    normalized = normalize_event(frame.data, event_name=frame.event)
    assert normalized is not None
    assert normalized["id"] == "e1"
    assert normalized["type"] == "session.idle"
    assert parser.feed_line("") is None

    trailing = SSEFrameParser()
    assert trailing.feed_line('data: {"id":"e2","type":"session.idle","data":{}}') is None
    last = trailing.finish()
    assert last is not None
    assert normalize_event(last.data) is not None
    assert trailing.finish() is None
