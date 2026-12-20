"""Bounded chat history pager (R-MEM-01 / D9).

The chat loads the newest page of a conversation (``MESSAGE_PAGE_SIZE`` rows)
and can page backwards through older history up to ``MAX_LOADED_MESSAGES``
total. Messages are de-duplicated by id so the inclusive ``before`` cursor can
re-fetch rows already shown without bubbling duplicates into the UI.

Flet-free: only the core ``Message`` dataclass and pure list bookkeeping.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from services.agent_sessions import Message

#: Rows requested per history page (newest page and each older page).
MESSAGE_PAGE_SIZE = 30

#: Hard cap on the messages kept in memory for one displayed conversation.
MAX_LOADED_MESSAGES = 150

#: Same epoch-seconds vs epoch-milliseconds heuristic as the DTO helpers.
_EPOCH_MS_THRESHOLD = 100_000_000_000


def _raw_ts(message: Message) -> int:
    try:
        return int(message.timestamp)
    except (TypeError, ValueError):
        return 0


def _is_ms(value: int) -> bool:
    return abs(value) > _EPOCH_MS_THRESHOLD


def _dedupe(rows: Iterable[Message]) -> list[Message]:
    """De-duplicate by id keeping first-seen order and the latest copy."""
    order: list[str] = []
    by_id: dict[str, Message] = {}
    for message in rows:
        if message.id not in by_id:
            order.append(message.id)
        by_id[message.id] = message
    return [by_id[message_id] for message_id in order]


@dataclass
class MessagePager:
    """In-memory window over one conversation's history."""

    messages: list[Message] = field(default_factory=list)
    has_more: bool = False
    oldest_ts_seconds: int | None = None
    _uses_ms: bool = field(default=False, repr=False, compare=False)

    def clear(self) -> None:
        """Forget every loaded message and reset paging state."""
        self.messages = []
        self.has_more = False
        self.oldest_ts_seconds = None
        self._uses_ms = False

    @property
    def before_cursor(self) -> int | None:
        """Inclusive ``before`` cursor for loading the page just older.

        ``before`` is compared against the raw persisted timestamp, so the
        seconds-level ``oldest_ts_seconds + 1`` window is converted back to
        milliseconds when the source uses millisecond epochs. ``+1`` keeps
        rows sharing the boundary instant eligible; the id de-dupe discards
        the overlap.
        """
        if self.oldest_ts_seconds is None:
            return None
        if self._uses_ms:
            return (self.oldest_ts_seconds + 1) * 1000
        return self.oldest_ts_seconds + 1

    def _refresh_oldest(self) -> None:
        if not self.messages:
            self.oldest_ts_seconds = None
            self._uses_ms = False
            return
        raw = min(_raw_ts(message) for message in self.messages)
        self._uses_ms = _is_ms(raw)
        self.oldest_ts_seconds = raw // 1000 if self._uses_ms else raw

    def merge_newer(
        self,
        rows: Iterable[Message],
        *,
        limit: int = MESSAGE_PAGE_SIZE,
    ) -> int:
        """Merge a freshly fetched newer page (ascending) into the window.

        On an empty window this installs the page and derives ``has_more``
        from the returned row count (a full page implies older pages may
        exist). On a non-empty window rows de-dupe by id (incoming wins) and
        keep chronological order; the oldest rows past the cap are dropped.
        Returns the number of new ids added.
        """
        raw_rows = list(rows)
        incoming = _dedupe(raw_rows)
        had_existing = bool(self.messages)
        existing_ids = {message.id for message in self.messages}
        new_count = sum(1 for message in incoming if message.id not in existing_ids)

        if not had_existing:
            merged = incoming
        else:
            by_id = {message.id: message for message in self.messages}
            order = [message.id for message in self.messages]
            for message in incoming:
                if message.id not in by_id:
                    order.append(message.id)
                by_id[message.id] = message
            merged = [by_id[message_id] for message_id in order]
            merged.sort(key=_raw_ts)

        if len(merged) > MAX_LOADED_MESSAGES:
            merged = merged[-MAX_LOADED_MESSAGES:]
        self.messages = merged
        if had_existing:
            self.has_more = self.has_more or (len(raw_rows) >= limit)
        else:
            self.has_more = bool(incoming) and len(raw_rows) >= limit
        self._refresh_oldest()
        return new_count if had_existing else len(merged)

    def merge_older(
        self,
        rows: Iterable[Message],
        *,
        max_loaded: int = MAX_LOADED_MESSAGES,
    ) -> int:
        """Prepend an older page, de-dupe by id and trim the oldest overflow.

        ``has_more`` goes ``False`` when the page was short, added no new ids,
        or the window reached ``max_loaded`` (further paging would only trim
        the rows it just fetched). Returns how many new ids remain visible.
        """
        raw_rows = list(rows)
        incoming = _dedupe(raw_rows)
        existing_ids = {message.id for message in self.messages}
        new_rows = [message for message in incoming if message.id not in existing_ids]
        if not new_rows:
            self.has_more = False
            self._refresh_oldest()
            return 0

        merged = _dedupe([*new_rows, *self.messages])
        merged.sort(key=_raw_ts)
        if len(merged) > max_loaded:
            merged = merged[-max_loaded:]
        self.messages = merged
        remaining_ids = {message.id for message in merged}
        added = sum(1 for message in new_rows if message.id in remaining_ids)
        self.has_more = (
            len(raw_rows) >= MESSAGE_PAGE_SIZE and len(merged) < max_loaded
        )
        self._refresh_oldest()
        return added


__all__ = [
    "MAX_LOADED_MESSAGES",
    "MESSAGE_PAGE_SIZE",
    "MessagePager",
]
