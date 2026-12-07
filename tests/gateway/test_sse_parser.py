"""SSE framing + reconnect backoff (R-FLET-03, T2.1).

The parser is transport-only: it joins multi-line ``data:`` fields, keeps the
last ``id:`` as the resume token, surfaces ``retry:`` hints and heartbeats, and
turns a blank line into a completed frame. The backoff is capped exponential
with jitter.
"""

from __future__ import annotations

from gateway.sse import (
    RESYNC_EVENT,
    SSEFrame,
    SSEParser,
    backoff_delay,
)


def _frames(*lines: str) -> list[SSEFrame]:
    return list(SSEParser().feed(lines))


def test_parses_id_event_and_data() -> None:
    frames = _frames(
        "id: 7",
        "event: turn.text",
        'data: {"text":"hola"}',
        "",
    )

    assert len(frames) == 1
    frame = frames[0]
    assert frame.last_event_id == 7
    assert frame.event == "turn.text"
    assert frame.data == '{"text":"hola"}'
    assert frame.has_payload is True
    assert frame.is_heartbeat is False


def test_multiline_data_is_joined_with_newlines() -> None:
    frames = _frames("data: line-1", "data: line-2", "data: line-3", "")

    assert len(frames) == 1
    assert frames[0].data == "line-1\nline-2\nline-3"


def test_comment_heartbeat_is_surfaced_without_payload() -> None:
    frames = _frames(": hb 42", "")

    assert len(frames) == 1
    frame = frames[0]
    assert frame.comment == "hb 42"
    assert frame.is_heartbeat is True
    assert frame.has_payload is False


def test_retry_hint_is_parsed_in_milliseconds() -> None:
    frames = _frames("retry: 3000", "")

    assert frames[0].retry_ms == 3000


def test_blank_line_with_no_fields_is_not_a_frame() -> None:
    assert _frames("", "") == []


def test_frames_are_independent_across_blocks() -> None:
    frames = _frames(
        "id: 1",
        "event: hello",
        "data: {}",
        "",
        "id: 2",
        "event: turn.started",
        "data: {}",
        "",
    )

    assert [frame.event for frame in frames] == ["hello", "turn.started"]
    assert [frame.last_event_id for frame in frames] == [1, 2]


def test_malformed_id_keeps_the_previous_value() -> None:
    parser = SSEParser()
    assert parser.feed_line("id: 5") is None
    assert parser.feed_line("id: not-a-number") is None
    frame = parser.feed_line("")
    assert frame is not None
    assert frame.last_event_id == 5


def test_resync_is_just_an_event_type() -> None:
    assert RESYNC_EVENT == "resync"


def test_backoff_is_capped_exponential() -> None:
    no_jitter = lambda: 0.0  # noqa: E731 - trivial test double

    assert backoff_delay(0, base=0.5, cap=30.0, jitter=0.5, rand=no_jitter) == 0.5
    assert backoff_delay(1, base=0.5, cap=30.0, jitter=0.5, rand=no_jitter) == 1.0
    assert backoff_delay(10, base=0.5, cap=30.0, jitter=0.5, rand=no_jitter) == 30.0


def test_backoff_adds_jitter_within_the_bounds() -> None:
    midpoint = backoff_delay(0, base=1.0, cap=30.0, jitter=0.5, rand=lambda: 0.5)

    # raw=1.0, jitter term=0.5*0.5*1.0=0.25
    assert midpoint == 1.25


def test_backoff_negative_attempt_is_treated_as_zero() -> None:
    assert backoff_delay(-3, base=1.0, cap=30.0, jitter=0.0, rand=lambda: 0.0) == 1.0
