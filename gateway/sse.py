"""Server-Sent Events framing and reconnect backoff (R-FLET-03).

The ``/v1/events`` stream is a plain ``text/event-stream``: the server writes
``id:``/``event:``/``data:`` fields terminated by a blank line, plus ``: hb``
comments for heartbeats. This module owns two transport-only concerns so the
HTTP adapter and its tests share ONE implementation:

* :class:`SSEParser` — an incremental, line-oriented frame parser. It joins
  multi-line ``data:`` fields with ``\\n``, keeps the last ``id:`` as the resume
  token (``Last-Event-ID``), surfaces ``retry:`` hints and heartbeats, and never
  imports the API/core (R-FLET-03).
* :func:`backoff_delay` — capped exponential backoff with jitter for reconnects.

The parser never interprets the JSON payload or the event vocabulary; that is
the adapter's job. A ``resync`` is just another frame the consumer reacts to.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass

#: The event type the server emits when a client must re-synchronise state.
RESYNC_EVENT = "resync"

#: The event type carrying the initial handshake / heartbeat cadence.
HELLO_EVENT = "hello"

#: The client-side event type surfaced for comment-only heartbeat frames.
HEARTBEAT_EVENT = "heartbeat"

#: Default reconnect backoff knobs (seconds): exponential base, hard cap, jitter.
DEFAULT_BASE_DELAY = 0.5
DEFAULT_MAX_DELAY = 30.0
DEFAULT_JITTER = 0.5


@dataclass(frozen=True, slots=True)
class SSEFrame:
    """One accumulated SSE frame (a block of fields ending in a blank line)."""

    event: str | None = None
    data: str = ""
    last_event_id: int | None = None
    retry_ms: int | None = None
    comment: str | None = None

    @property
    def is_heartbeat(self) -> bool:
        """True for a comment-only frame (``: hb N``) with no payload."""
        return self.comment is not None and self.event is None and not self.data

    @property
    def has_payload(self) -> bool:
        """True when the frame carries an ``event`` or ``data`` to dispatch."""
        return self.event is not None or bool(self.data)


class SSEParser:
    """Incremental parser turning SSE lines into :class:`SSEFrame` values.

    Feed one line at a time with :meth:`feed_line`; a completed frame is returned
    on the blank-line terminator (``None`` otherwise). :meth:`feed` is the batch
    convenience over any iterable of lines.
    """

    def __init__(self) -> None:
        self._data: list[str] = []
        self._event: str | None = None
        self._last_event_id: int | None = None
        self._retry_ms: int | None = None
        self._comment: str | None = None

    def feed_line(self, line: str) -> SSEFrame | None:
        """Consume one line; return a frame when a block is complete."""
        if line == "":
            return self._flush()

        if line.startswith(":"):
            # A comment line (heartbeat). Kept so callers can observe ``: hb``.
            self._comment = line[1:].strip()
            return None

        field, separator, value = line.partition(":")
        if not separator:
            # A field with no colon has an empty value (per the SSE spec).
            field, value = line, ""
        elif value.startswith(" "):
            value = value[1:]

        if field == "data":
            self._data.append(value)
        elif field == "event":
            self._event = value
        elif field == "id":
            self._last_event_id = _parse_int(value, default=self._last_event_id)
        elif field == "retry":
            self._retry_ms = _parse_int(value, default=self._retry_ms)
        return None

    def feed(self, lines: Iterable[str]) -> Iterator[SSEFrame]:
        """Yield every complete frame from ``lines`` (blank line = terminator)."""
        for line in lines:
            frame = self.feed_line(line)
            if frame is not None:
                yield frame

    def _flush(self) -> SSEFrame | None:
        """Emit the accumulated block (or ``None`` for a truly empty one)."""
        if (
            not self._data
            and self._event is None
            and self._last_event_id is None
            and self._retry_ms is None
            and self._comment is None
        ):
            return None

        frame = SSEFrame(
            event=self._event,
            data="\n".join(self._data),
            last_event_id=self._last_event_id,
            retry_ms=self._retry_ms,
            comment=self._comment,
        )
        self._data = []
        self._event = None
        self._last_event_id = None
        self._retry_ms = None
        self._comment = None
        return frame


def _parse_int(value: str, *, default: int | None) -> int | None:
    """Parse an integer field, ignoring a malformed value (keep the default)."""
    try:
        return int(value.strip())
    except (TypeError, ValueError):
        return default


def backoff_delay(
    attempt: int,
    *,
    base: float = DEFAULT_BASE_DELAY,
    cap: float = DEFAULT_MAX_DELAY,
    jitter: float = DEFAULT_JITTER,
    rand: Callable[[], float] = random.random,
) -> float:
    """Return the delay before reconnect ``attempt`` (0-based), with jitter.

    Capped exponential backoff: ``min(cap, base * 2**attempt)`` plus a fraction
    of jitter (``rand()`` in ``[0, 1)``), so a fleet of clients does not stampede
    the server after a shared outage while a single client still retries fast.
    """
    exponent = max(attempt, 0)
    raw = min(cap, base * (2.0**exponent))
    return raw + rand() * jitter * raw


__all__ = [
    "HEARTBEAT_EVENT",
    "HELLO_EVENT",
    "RESYNC_EVENT",
    "SSEFrame",
    "SSEParser",
    "backoff_delay",
]
