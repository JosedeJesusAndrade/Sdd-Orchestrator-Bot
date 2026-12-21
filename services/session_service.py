"""SessionService: session merge/discover/adopt/delete, frontend-agnostic.

Moves the session business logic out of ``handlers/sessions.py`` (B9-B14) so a
second frontend can reuse it. This module is PTB-free.

Design decisions (design ``sdd/flet-preparation/design`` #426):
  - ``SessionStore`` stays the single source of truth for bot sessions; only
    ``fetch_opencode_sessions`` is used for discovery (no third reader).
  - The ``invalidate_opencode_sessions_cache()`` call lives HERE, once per
    mutating operation (create/switch/adopt/delete), not in the handlers.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from core_config import DEFAULT_SESSION_NAME
from services.agent_sessions import (
    InvalidSessionIdError,
    SessionCatalog,
    is_valid_real_id,
)
from services.session_commands import (
    SessionAdopted,
    SessionCommand,
    SessionCommandKind,
    SessionCreated,
    SessionDeleted,
    SessionDiscovered,
    SessionInfoResult,
    SessionListed,
    SessionOutcome,
    SessionSwitched,
    SessionUsage,
)
from services.session_store import (
    SessionExistsError,
    SessionInfo,
    SessionNotFoundError,
    SessionStore,
)
from utils.logging import get_module_logger, log_exception, mask_conversation_key

if TYPE_CHECKING:
    from collections.abc import Mapping

    from services.conversation import ConversationKey
    from services.effective_workdir import EffectiveWorkdir

logger = get_module_logger(__name__)

_SESSION_NAME_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,30}$")

#: Injected infrastructure seams (C3, R-PORT-01). The defaults below lazy-import
#: the concrete infra so this module stays import-clean; composition (and tests)
#: can swap any of them without editing the service (OCP/DIP).
SessionsFetcher = Callable[[], Awaitable[list[dict[str, Any]]]]
SessionStats = Callable[[str], Awaitable[dict[str, Any]]]
CacheInvalidator = Callable[[], None]


def is_valid_session_name(name: str) -> bool:
    """Return whether ``name`` satisfies the adopt/create naming rule.

    Single source of truth for the ``^[a-zA-Z0-9_-]{1,30}$`` invariant so the
    API edge, ``adopt`` and any future caller cannot diverge.
    """
    return _SESSION_NAME_PATTERN.fullmatch(name) is not None


def _ms_to_iso(value: object) -> str | None:
    """Convert an epoch-millisecond value to ISO 8601 UTC, best-effort."""
    if value is None or isinstance(value, bool):
        return None
    try:
        millis = int(str(value))
    except (TypeError, ValueError):
        return None
    try:
        return datetime.fromtimestamp(millis / 1000, tz=UTC).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _normalize_model(value: object) -> str | None:
    """Render the stored JSON model text as ``providerID/id``."""
    if value is None:
        return None

    if isinstance(value, dict):
        parsed: object = value
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return text

    if isinstance(parsed, dict):
        provider = parsed.get("providerID")
        model_id = parsed.get("id")
        if isinstance(provider, str) and isinstance(model_id, str) and provider and model_id:
            return f"{provider}/{model_id}"
        return None

    return str(parsed)


@dataclass(frozen=True)
class DiscoveredSession:
    """An OpenCode session found through the CLI, with adoption metadata."""

    id: str
    title: str
    updated: str = ""
    adopted_name: str | None = None
    prompt_count: int = 0


@dataclass(frozen=True)
class SessionListSnapshot:
    """Bot-managed sessions plus OpenCode sessions not yet adopted.

    Both collections are tuples so the frozen dataclass is genuinely
    immutable: a caller cannot append to the "snapshot".
    """

    sessions: tuple[SessionInfo, ...]
    unadopted: tuple[DiscoveredSession, ...]


@dataclass(frozen=True)
class DeleteOutcome:
    """Result of an app-only ``/session delete`` (SS-03).

    ``opencode_kept`` is always ``True``: the app removes only the bot record,
    never the agent history. ``opencode_id`` is the removed session's real id
    when it had one, so the view can warn the user that the history still
    exists.
    """

    deleted_name: str
    opencode_kept: bool
    opencode_id: str | None


@dataclass(frozen=True)
class SessionDetails:
    """The RAW data behind ``/session info``, formatted by the view.

    The core never decides display strings: ``real_id`` truncation, the
    ``(sin ID aún)`` placeholder, the ``nunca`` fallback and the relative time
    all live in the frontend. ``enrichment`` is the raw OpenCode DB map
    (``message_count`` / ``created_at`` / ``model`` when present).
    """

    name: str
    real_id: str | None
    title: str
    created: str
    last_used: str | None
    prompt_count: int
    enrichment: Mapping[str, object]


class SessionNotDiscoveredError(Exception):
    """Raised when adopting a real ID that OpenCode does not know about."""

    def __init__(self, real_id: str) -> None:
        self.real_id = real_id
        super().__init__(f"OpenCode session '{real_id}' not found")


class InvalidSessionNameError(ValueError):
    """Raised when an adoption target name fails the naming rules."""

    def __init__(self, name: str) -> None:
        self.name = name
        super().__init__(f"Invalid session name: '{name}'")


class InvalidSessionTargetError(ValueError):
    """Raised when a provided session target is blank/whitespace-only (F-P1).

    Mapped to ``422 invalid_value/session`` so a client that sends
    ``{"session": "   "}`` gets a clear validation error instead of silently
    running the turn on the active session.
    """

    def __init__(self, target: str) -> None:
        self.target = target
        super().__init__(f"Invalid session target: {target!r}")


async def _default_fetch_sessions() -> list[dict[str, Any]]:
    """Default session fetcher; lazy-imports the concrete infra (R-PORT-01)."""
    from persistence.sessions import fetch_opencode_sessions

    return await fetch_opencode_sessions()


def _default_invalidate_sessions_cache() -> None:
    """Default cache invalidator; lazy-imports the concrete infra (R-PORT-01)."""
    from persistence.sessions import invalidate_opencode_sessions_cache

    invalidate_opencode_sessions_cache()


def _db_table_names(rows: list[dict[str, Any]]) -> set[str]:
    names: set[str] = set()
    for row in rows:
        name = row.get("name")
        if isinstance(name, str) and name:
            names.add(name)
    return names


async def default_session_stats(real_id: str) -> dict[str, Any]:
    """Query OpenCode's DB for visible message count / created_at / model.

    Validates ``real_id`` BEFORE any SQL so untrusted input is never
    interpolated (R-PORT-04). Prefers v2 tables (``session_message`` visible
    predicate + ``session_v2`` row) with legacy fallback when v2 tables are
    absent; reads go directly to SQLite via ``query_opencode_db`` (no CLI).

    This is the PUBLIC default injected by ``composition`` (R-PORT-01); the
    private ``_default_session_stats`` name is kept as a thin alias for backward
    compatibility with existing callers.
    """
    from opencode.client import query_opencode_db
    from services.opencode_v2.db import build_visible_count_sql, has_v2_tables

    data: dict[str, Any] = {}
    if not is_valid_real_id(real_id):
        return data

    table_rows = await query_opencode_db(
        "SELECT name FROM sqlite_master WHERE type = 'table'",
        raise_on_error=True,
    )
    tables = _db_table_names(table_rows)
    if has_v2_tables(tables):
        count_sql = build_visible_count_sql(
            real_id,
            include_parts="session_part" in tables,
            include_legacy_messages={"message", "part"} <= tables,
        )
    else:
        count_sql = f"SELECT COUNT(*) as count FROM message WHERE session_id = '{real_id}'"
    msg_rows = await query_opencode_db(count_sql, raise_on_error=True)
    if msg_rows:
        data["message_count"] = msg_rows[0].get("count", "?")

    session_rows: list[dict[str, Any]]
    if has_v2_tables(tables) and "session_v2" in tables:
        session_rows = await query_opencode_db(
            f"SELECT time_created, model FROM session_v2 WHERE id = '{real_id}'",
            raise_on_error=True,
        )
        if not session_rows and "session" in tables:
            session_rows = await query_opencode_db(
                f"SELECT time_created, model FROM session WHERE id = '{real_id}'",
                raise_on_error=True,
            )
    else:
        session_rows = await query_opencode_db(
            f"SELECT time_created, model FROM session WHERE id = '{real_id}'",
            raise_on_error=True,
        )
    if session_rows:
        row = session_rows[0]
        created_at = _ms_to_iso(row.get("time_created"))
        if created_at:
            data["created_at"] = created_at
        model = _normalize_model(row.get("model"))
        if model:
            data["model"] = model
    return data


#: Backward-compatible alias for the former private name (kept a thin alias).
_default_session_stats = default_session_stats


class SessionService:
    """Session operations shared by every frontend."""

    def __init__(
        self,
        session_store: SessionStore,
        *,
        catalog: SessionCatalog | None = None,
        effective_workdir: EffectiveWorkdir | None = None,
        fetch_sessions: SessionsFetcher | None = None,
        session_stats: SessionStats | None = None,
        invalidate_sessions_cache: CacheInvalidator | None = None,
    ) -> None:
        self._store = session_store
        self._catalog = catalog
        # Injected by ``build_prompt_stack`` so per-session workdir stamps use
        # the SAME resolved path as prompts/history (WD-02).
        self._effective_workdir = effective_workdir
        # C3 seams (R-PORT-01): defaults preserve today's behavior exactly.
        self._fetch_sessions: SessionsFetcher = fetch_sessions or _default_fetch_sessions
        self._session_stats: SessionStats = session_stats or default_session_stats
        self._invalidate: CacheInvalidator = (
            invalidate_sessions_cache or _default_invalidate_sessions_cache
        )

    async def get_info(
        self, conversation_id: ConversationKey, name: str | None = None
    ) -> SessionDetails:
        """Resolve a session (explicit / active / default) and return its RAW data.

        Raises:
            SessionNotFoundError: when the resolved target does not exist. The
                exception message carries the resolved name so the view can
                render the not-found copy.
        """
        sessions = await self._store.list_sessions(conversation_id)
        active_session = await self._store.get_active_session(conversation_id)
        target_name = (
            name if name else (active_session.name if active_session else DEFAULT_SESSION_NAME)
        )

        target = next((s for s in sessions if s.name == target_name), None)
        if target is None:
            raise SessionNotFoundError(target_name)

        enrichment = await self.enrich(target.real_id)
        return SessionDetails(
            name=target.name,
            real_id=target.real_id,
            title=target.title,
            created=target.created,
            last_used=target.last_used,
            prompt_count=target.prompt_count,
            enrichment=enrichment,
        )

    async def dispatch(
        self, conversation_id: ConversationKey, command: SessionCommand
    ) -> SessionOutcome:
        """Execute a parsed ``/session`` command and return a typed outcome.

        Missing required arguments yield :class:`SessionUsage` without touching
        the store. Domain errors (``SessionExistsError``,
        ``SessionNotFoundError``, ``InvalidSessionNameError``,
        ``SessionNotDiscoveredError``) propagate so the view maps them to copy.
        """
        kind = command.kind

        if kind is SessionCommandKind.NEW:
            if not command.name:
                return SessionUsage(kind=kind)
            return SessionCreated(await self.create(conversation_id, command.name))

        if kind is SessionCommandKind.LIST:
            return SessionListed(await self.list_with_discovered(conversation_id))

        if kind is SessionCommandKind.SWITCH:
            if not command.name:
                return SessionUsage(kind=kind)
            return SessionSwitched(await self.switch(conversation_id, command.name))

        if kind is SessionCommandKind.DELETE:
            if not command.name:
                return SessionUsage(kind=kind)
            outcome = await self.delete(conversation_id, command.name)
            return SessionDeleted(name=outcome.deleted_name, real_id=outcome.opencode_id)

        if kind is SessionCommandKind.INFO:
            return SessionInfoResult(await self.get_info(conversation_id, command.name))

        if kind is SessionCommandKind.DISCOVER:
            return SessionDiscovered(await self.discover(conversation_id))

        if kind is SessionCommandKind.ADOPT:
            if not command.real_id or not command.name:
                return SessionUsage(kind=kind)
            await self.adopt(conversation_id, command.real_id, command.name)
            return SessionAdopted(name=command.name, real_id=command.real_id)

        return SessionUsage(kind=kind, raw=command.raw)

    async def create(self, conversation_id: ConversationKey, name: str) -> SessionInfo:
        """Create a named session and invalidate the discovery cache."""
        session = await self._store.create_session(conversation_id, name)
        self._invalidate()
        return session

    async def ensure_active(self, conversation_id: ConversationKey) -> SessionInfo:
        """Ensure the key has an active bot session (SS-01).

        ``PromptService`` calls this before the first prompt so the OpenCode
        session id created by that prompt has a bot session to persist into.
        Idempotent: an already-active session is returned untouched.

        The "ensure" POLICY lives here (the service layer); the store only
        exposes the primitives it is composed from. Resolution order:
        current active -> activate an existing ``default`` -> create ``default``.
        """
        active = await self._store.get_active_session(conversation_id)
        if active is not None:
            return active

        sessions = await self._store.list_sessions(conversation_id)
        if any(session.name == DEFAULT_SESSION_NAME for session in sessions):
            return await self._store.switch_session(conversation_id, DEFAULT_SESSION_NAME)

        return await self._store.create_session(conversation_id, DEFAULT_SESSION_NAME)

    async def resolve_or_active(
        self, conversation_id: ConversationKey, requested: str | None
    ) -> SessionInfo:
        """Resolve a requested target; the SINGLE owner of the session policy (F-P1).

        - ``None``/absent -> the active session (``ensure_active``; compat).
        - blank/whitespace-only -> :class:`InvalidSessionTargetError` (``422``).
        - starts with ``ses_`` -> validate + resolve by ``real_id``; unknown ->
          ``SessionNotFoundError`` (``404``).
        - anything else -> resolve by session name; unknown ->
          ``SessionNotFoundError`` (``404``). A provided-but-unknown target NEVER
          silently falls back to the active session.
        """
        if requested is None:
            return await self.ensure_active(conversation_id)

        target = requested.strip()
        if not target:
            raise InvalidSessionTargetError(requested)

        sessions = await self._store.list_sessions(conversation_id)
        if target.startswith("ses_"):
            if not is_valid_real_id(target):
                raise InvalidSessionIdError(target)
            match = next((s for s in sessions if s.real_id == target), None)
        else:
            match = next((s for s in sessions if s.name == target), None)

        if match is None:
            raise SessionNotFoundError(target)
        return match

    async def new_chat(self, conversation_id: ConversationKey) -> SessionInfo:
        """Create and activate the next free ``chat-N`` session (SS-02).

        The name is the smallest positive ``N`` whose ``chat-N`` is unused. The
        session is active immediately with ``last_used=now``, ``prompt_count=0``
        and ``real_id=None``. No OpenCode session is pre-created (F-09): the
        first prompt creates it. The effective workdir is stamped on the record
        (SS-05).
        """
        # R-SESS-03: drop abandoned empty drafts before creating a new one so
        # the list never accumulates stale "+" sessions (the active draft is
        # preserved).
        await self.prune_empty_drafts(conversation_id)
        existing = await self._store.list_sessions(conversation_id)
        taken = {session.name for session in existing}
        index = 1
        while f"chat-{index}" in taken:
            index += 1
        name = f"chat-{index}"

        workdir: str | None = None
        if self._effective_workdir is not None:
            workdir = str((await self._effective_workdir.resolve(conversation_id)).path)

        session = await self._store.create_session(
            conversation_id,
            name,
            workdir=workdir,
            last_used=datetime.now(UTC).isoformat(),
        )
        self._invalidate()
        return session

    async def prune_empty_drafts(self, conversation_id: ConversationKey) -> list[str]:
        """Delete abandoned EMPTY drafts, keeping the active one (R-SESS-03).

        A draft is empty when it has no ``real_id`` and ``prompt_count == 0``.
        Drafts with at least one prompt (even a failed turn) are preserved, and
        the currently active draft is never pruned (a single reusable draft is
        allowed). Uses the low-level store primitive so no ``default`` is
        resurrected. Returns the names that were removed.
        """
        sessions = await self._store.list_sessions(conversation_id)
        pruned: list[str] = []
        for session in sessions:
            if session.is_active:
                continue
            if session.real_id is None and session.prompt_count == 0:
                await self._store.prune_session(conversation_id, session.name)
                pruned.append(session.name)
        return pruned

    async def rename(
        self, conversation_id: ConversationKey, real_id: str, title: str
    ) -> SessionInfo | None:
        """Rename a bot-bound session by its OpenCode ``real_id`` (additive).

        ``SessionStore.update_session_title`` is keyed by the bot session NAME,
        so the name is resolved from ``real_id`` through ``list_sessions``. Only
        a session that already carries that real id is renameable; an unbound
        ``real_id`` (orphan or unknown) and a blank title are SILENT no-ops that
        return ``None`` — never an exception. Renaming touches neither OpenCode
        nor the discovery cache, and re-applying the same title is a no-op.
        """
        sessions = await self._store.list_sessions(conversation_id)
        target = next(
            (session for session in sessions if session.real_id and session.real_id == real_id),
            None,
        )
        if target is None:
            return None

        cleaned = title.strip()
        if not cleaned:
            return None
        if cleaned == target.title:
            return target

        await self._store.update_session_title(conversation_id, target.name, cleaned)
        return replace(target, title=cleaned)

    async def switch(self, conversation_id: ConversationKey, name: str) -> SessionInfo:
        """Switch the active session and invalidate the discovery cache."""
        session = await self._store.switch_session(conversation_id, name)
        self._invalidate()
        return session

    async def list_with_discovered(self, conversation_id: ConversationKey) -> SessionListSnapshot:
        """Merge bot sessions with OpenCode-discovered, not-yet-adopted ones."""
        bot_sessions = await self._store.list_sessions(conversation_id)
        bot_ids = {s.real_id for s in bot_sessions if s.real_id}

        try:
            oc_sessions = await self._fetch_sessions()
        except Exception:
            log_exception(
                "oc_sessions_fetch_failed",
                module=__name__,
                level=logging.DEBUG,
            )
            oc_sessions = []

        unadopted = [
            DiscoveredSession(
                id=oc["id"],
                title=oc.get("title", oc["id"][:16]),
                updated=oc.get("updated", ""),
            )
            for oc in oc_sessions
            if oc["id"] not in bot_ids
        ]
        return SessionListSnapshot(sessions=tuple(bot_sessions), unadopted=tuple(unadopted))

    async def discover(self, conversation_id: ConversationKey) -> list[DiscoveredSession]:
        """Return every OpenCode session annotated with its adoption status."""
        oc_sessions = await self._fetch_sessions()
        sessions = await self._store.list_sessions(conversation_id)
        adopted_map = {s.real_id: s.name for s in sessions if s.real_id}

        discovered: list[DiscoveredSession] = []
        for oc in oc_sessions:
            sid = oc["id"]
            friendly_name = adopted_map.get(sid)
            prompt_count = 0
            if friendly_name:
                matching = next((s for s in sessions if s.name == friendly_name), None)
                prompt_count = matching.prompt_count if matching else 0
            discovered.append(
                DiscoveredSession(
                    id=sid,
                    title=oc.get("title", sid[:16]),
                    updated=oc.get("updated", ""),
                    adopted_name=friendly_name,
                    prompt_count=prompt_count,
                )
            )
        return discovered

    async def list_discovered(self) -> list[DiscoveredSession]:
        """Return every OpenCode session, WITHOUT bot adoption annotation.

        A conversation-agnostic discovery seam for startup diagnostics, so the
        entry point never reaches into ``persistence``/``opencode`` directly
        (R-LEAK-01 / S7). Adoption status is resolved by :meth:`discover` when a
        conversation key is available.
        """
        oc_sessions = await self._fetch_sessions()
        return [
            DiscoveredSession(
                id=oc["id"],
                title=oc.get("title", oc["id"][:16]),
                updated=oc.get("updated", ""),
            )
            for oc in oc_sessions
        ]

    async def explore_schema(self) -> dict[str, list[str]]:
        """Return the OpenCode DB ``table -> columns`` schema (EXPLORE_DB).

        A diagnostic seam so the entry point keeps no raw ``opencode`` import
        (S7). Best-effort: the caller decides how to log the result. The table
        name is constrained to the safe identifier pattern before ``PRAGMA``.
        """
        from opencode.client import query_opencode_db

        schema: dict[str, list[str]] = {}
        tables = await query_opencode_db(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        )
        for table in tables:
            name = table.get("name", "")
            if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_]+", name):
                continue
            columns = await query_opencode_db(
                f"PRAGMA table_info({name})", allowed_pattern=r"^[a-zA-Z0-9_]+$"
            )
            schema[name] = [column.get("name", "?") for column in columns]
        return schema

    async def delete(self, conversation_id: ConversationKey, name: str) -> DeleteOutcome:
        """Remove ONLY the bot session record; keep the agent history (SS-03).

        The app must never destroy OpenCode history silently. The removed
        session's ``real_id`` is returned as ``opencode_id`` so the view can
        warn that the conversation still exists as an orphan.

        Raises:
            SessionNotFoundError: when ``name`` does not exist for this key.
        """
        real_id = await self._store.delete_session(conversation_id, name)
        self._invalidate()

        logger.info(
            "Session deleted (OpenCode history kept)",
            extra={
                "event": "session_deleted_app_only",
                "session_name": name,
                "opencode_id": real_id,
                "chat_id_masked": mask_conversation_key(conversation_id),
            },
        )
        return DeleteOutcome(
            deleted_name=name,
            opencode_kept=True,
            opencode_id=real_id,
        )

    async def enrich(self, real_id: str | None) -> dict[str, Any]:
        """Query OpenCode's DB for message count / created_at / model.

        Validates the id BEFORE invoking the injected ``session_stats`` callable
        (R-PORT-04), so an invalid id performs zero queries. The callable's own
        default also re-validates before SQL as defense in depth.
        """
        if not real_id or not is_valid_real_id(real_id):
            return {}

        try:
            return await self._session_stats(real_id)
        except Exception:
            log_exception(
                "oc_db_enrich_failed",
                module=__name__,
                level=logging.WARNING,
                real_id=real_id,
            )
            return {}

    async def adopt(self, conversation_id: ConversationKey, real_id: str, name: str) -> None:
        """Adopt an existing OpenCode session under a bot-managed name.

        A ``real_id`` binds to at most ONE bot session (R-TURN-02 / F-P2). The
        binding goes through the de-duplicated
        :meth:`SessionStore.update_session_id_for`; re-adopting the same id under
        the same name is an idempotent success, while adopting it under a
        different name is a conflict.

        Raises:
            InvalidSessionNameError: if ``name`` fails the naming rules.
            SessionNotDiscoveredError: if ``real_id`` is unknown to OpenCode.
            SessionExistsError: if ``name`` is already used, or if ``real_id`` is
                already bound to a different session.
        """
        if not is_valid_session_name(name):
            raise InvalidSessionNameError(name)

        if self._catalog is not None:
            summary = await self._catalog.get_session(real_id)
            if summary is None:
                raise SessionNotDiscoveredError(real_id)
            title = summary.title
        else:
            oc_sessions = await self._fetch_sessions()
            oc_by_id = {s["id"]: s for s in oc_sessions}

            if real_id not in oc_by_id:
                raise SessionNotDiscoveredError(real_id)
            title = oc_by_id[real_id].get("title", name)

        existing = await self._store.list_sessions(conversation_id)

        # F-P2: refuse to create a second binding for an already-adopted id.
        bound = next((s for s in existing if s.real_id == real_id), None)
        if bound is not None:
            if bound.name == name:
                logger.info(
                    "Session already adopted (idempotent)",
                    extra={
                        "event": "session_adopt_idempotent",
                        "session_name": name,
                        "session_id": real_id,
                        "chat_id_masked": mask_conversation_key(conversation_id),
                    },
                )
                return
            raise SessionExistsError(
                f"OpenCode session '{real_id}' is already bound to '{bound.name}'"
            )

        if any(s.name == name for s in existing):
            raise SessionExistsError(f"Session '{name}' already exists")

        await self._store.create_session(conversation_id, name)
        await self._store.update_session_id_for(conversation_id, name, real_id)
        await self._store.update_session_title(conversation_id, name, title)
        self._invalidate()

        logger.info(
            "Session '%s' adopted (%s) for %s",
            name,
            real_id,
            mask_conversation_key(conversation_id),
        )
