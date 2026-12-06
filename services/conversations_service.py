"""ConversationsService: compose agent history with bot session state.

The agent seam supplies the read-only history (``AgentSessions``); adoption and
activation remain bot state, so they stay in ``SessionService``/``SessionStore``.
This service only merges and delegates — it never talks to OpenCode directly.

The fused sidebar snapshot (O2) is a product concept, so it is composed here
rather than in a transport: any client gets the same single call.
"""

from __future__ import annotations

import getpass
import logging
import os
import re
import unicodedata
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from services.agent_sessions import (
    AgentSessions,
    ConversationSummary,
    InvalidSessionIdError,
    Message,
    is_valid_real_id,
)
from services.effective_workdir import env_fallback_workdir
from services.session_service import SessionService
from services.session_store import SessionInfo, SessionNotFoundError, SessionStore
from utils.logging import get_module_logger, log_exception, mask_conversation_key

if TYPE_CHECKING:
    from services.conversation import ConversationKey
    from services.effective_workdir import EffectiveWorkdir
    from services.prompt_service import PromptService

_SLUG_MAX_LENGTH = 30
_DEFAULT_PROFILE_NAME = "Local"

logger = get_module_logger(__name__)


class ConversationHistoryError(Exception):
    """Typed failure raised when the agent history source cannot be read.

    SS-04: a DB/transport failure MUST NOT degrade into a misleading empty
    list; the view maps this to copy.
    """


@dataclass(frozen=True)
class SidebarSnapshot:
    """The fused sidebar payload (O13, R-CONV-01).

    ``state`` is the server-derived turn state (``idle``/``running``); callers
    render it without polling.
    """

    sessions: list[ConversationSummary]
    active_real_id: str | None
    workdir: str
    model: str
    profile_name: str
    state: str
    active_name: str | None = None


def _profile_name() -> str:
    """Best-effort local profile name (same data the Flet sidebar footer uses)."""
    try:
        return getpass.getuser() or _DEFAULT_PROFILE_NAME
    except Exception:
        return _DEFAULT_PROFILE_NAME


def _slugify(title: str, real_id: str) -> str:
    """Turn a conversation title into a valid bot session name."""
    normalized = unicodedata.normalize("NFKD", title)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")
    slug = slug[:_SLUG_MAX_LENGTH].rstrip("-")
    return slug or f"ses-{real_id[-6:].lower()}"


def _unique_name(base: str, taken: set[str]) -> str:
    """Return ``base``, or the first free ``base-2``, ``base-3``, ... suffix."""
    if base not in taken:
        return base

    counter = 2
    while True:
        suffix = f"-{counter}"
        candidate = f"{base[: _SLUG_MAX_LENGTH - len(suffix)].rstrip('-')}{suffix}"
        if candidate not in taken:
            return candidate
        counter += 1


def _prefer_session(current: SessionInfo, candidate: SessionInfo) -> SessionInfo:
    """Deterministic winner when two bindings share a ``real_id`` (F-P6)."""
    if current.is_active != candidate.is_active:
        return current if current.is_active else candidate
    if current.prompt_count != candidate.prompt_count:
        return current if current.prompt_count > candidate.prompt_count else candidate
    return current


def _dedupe_by_real_id(
    stored: list[SessionInfo], conversation_id: ConversationKey
) -> dict[str, SessionInfo]:
    """Collapse legacy duplicate ``real_id`` bindings deterministically (F-P6).

    F-P2 guarantees a ``real_id`` binds to one session; this defends against a
    store written before that guarantee. The winner prefers the active session,
    then the one with more prompts, then the first seen. A dropped binding is
    always logged so a handle never disappears silently.
    """
    by_real_id: dict[str, SessionInfo] = {}
    for info in stored:
        if not info.real_id:
            continue
        current = by_real_id.get(info.real_id)
        if current is None:
            by_real_id[info.real_id] = info
            continue
        winner = _prefer_session(current, info)
        loser = info if winner is current else current
        by_real_id[info.real_id] = winner
        logger.warning(
            "Duplicate real_id in session store; keeping one binding",
            extra={
                "event": "session_real_id_duplicate",
                "chat_id_masked": mask_conversation_key(conversation_id),
                "session_id": info.real_id,
                "kept_name": winner.name,
                "dropped_name": loser.name,
            },
        )
    return by_real_id


class ConversationsService:
    """Frontend-agnostic operations for the conversations screen."""

    def __init__(
        self,
        agent_sessions: AgentSessions,
        session_service: SessionService,
        session_store: SessionStore,
        *,
        effective_workdir: EffectiveWorkdir | None = None,
        prompt_service: PromptService | None = None,
    ) -> None:
        self._agent_sessions = agent_sessions
        self._session_service = session_service
        self._session_store = session_store
        # Injected by ``build_prompt_stack``; production always passes it so the
        # history is scoped to the SAME workdir prompts run in (WD-02).
        self._effective_workdir = effective_workdir
        # Injected by ``build_prompt_stack`` so the fused sidebar can report the
        # server-derived turn state in one call (O2).
        self._prompt_service = prompt_service

    async def sidebar(self, conversation_id: ConversationKey) -> SidebarSnapshot:
        """Compose the fused sidebar snapshot in one service call (O2, O13).

        Moves the five-call fusion and the ``getpass`` profile lookup out of the
        transport so any client (APK, Flet, Telegram) gets the same product view.
        """
        sessions = await self.list_conversations(conversation_id)
        active = await self._session_store.get_active_session(conversation_id)
        workdir = (
            str((await self._effective_workdir.resolve(conversation_id)).path)
            if self._effective_workdir is not None
            else str(env_fallback_workdir())
        )
        model = await self._session_store.get_model(conversation_id)
        running = (
            self._prompt_service.any_running(conversation_id)
            if self._prompt_service is not None
            else False
        )
        return SidebarSnapshot(
            sessions=sessions,
            active_real_id=active.real_id if active is not None else None,
            workdir=workdir,
            model=model,
            profile_name=_profile_name(),
            state="running" if running else "idle",
            active_name=active.name if active is not None else None,
        )

    def _session_busy(self, conversation_id: ConversationKey, name: str | None) -> bool:
        """Per-session turn state for the sidebar row (R-SESS-01, R-API-06)."""
        if name is None or self._prompt_service is None:
            return False
        return self._prompt_service.is_running(conversation_id, name)

    async def workdir_peers(
        self, conversation_id: ConversationKey, name: str
    ) -> list[str]:
        """Sessions with an active turn sharing ``name``'s RESOLVED workdir.

        The comparison belongs to the core (R-WORKDIR-01): the UI only renders
        the returned names, it never recomputes the intersection. Candidates are
        the sessions with a turn in flight (server truth ∪ local tasks); the
        workdir is resolved with the SAME resolver prompts run in and compared
        with ``os.path.normcase`` so a case-only difference on Windows is not a
        false negative. The named session itself is always excluded.
        """
        if self._prompt_service is None or self._effective_workdir is None:
            return []
        # Include RESERVED (just-accepted, not yet running) peers so a turn that
        # is about to run still triggers the warning (R-WORKDIR-01).
        active = self._prompt_service.active_session_names(conversation_id)
        candidates = sorted(peer for peer in active if peer != name)
        if not candidates:
            return []
        try:
            target = await self._effective_workdir.resolve_for(conversation_id, name)
        except Exception as exc:
            log_exception(
                "workdir_peers_resolve_failed",
                module=__name__,
                level=logging.WARNING,
                error_type=type(exc).__name__,
                session_name=name,
            )
            return []
        target_key = os.path.normcase(str(target.path))
        peers: list[str] = []
        for peer in candidates:
            try:
                resolved = await self._effective_workdir.resolve_for(conversation_id, peer)
            except Exception as exc:
                log_exception(
                    "workdir_peers_peer_resolve_failed",
                    module=__name__,
                    level=logging.WARNING,
                    error_type=type(exc).__name__,
                    session_name=peer,
                )
                continue
            if os.path.normcase(str(resolved.path)) == target_key:
                peers.append(peer)
        return peers

    async def list_conversations(
        self, conversation_id: ConversationKey
    ) -> list[ConversationSummary]:
        """Merge the store ∪ engine into one listable set (R-SESS-01..03).

        Engine summaries drive the real conversations (dedupe by ``real_id``),
        annotated with their adoption handle and per-session busy state. Store
        drafts (``real_id is None``) become first-class rows so a "+" session is
        listable BEFORE its first prompt. Abandoned empty drafts are pruned
        lazily here.
        """
        await self._session_service.prune_empty_drafts(conversation_id)

        directory: str | None = None
        if self._effective_workdir is not None:
            directory = str((await self._effective_workdir.resolve(conversation_id)).path)

        try:
            summaries = await self._agent_sessions.list_sessions(directory=directory)
            stored = await self._session_store.list_sessions(conversation_id)
        except Exception as exc:
            raise ConversationHistoryError(str(exc)) from exc

        active_name = next((s.name for s in stored if s.is_active), None)
        by_real_id = _dedupe_by_real_id(stored, conversation_id)

        drafts = [
            ConversationSummary(
                real_id=None,
                title=info.title,
                created_at=0,
                updated_at=0,
                message_count=0,
                directory=directory or "",
                agent="",
                is_active=info.is_active,
                adopted_name=info.name,
                name=info.name,
                pending=True,
                busy=self._session_busy(conversation_id, info.name),
            )
            for info in stored
            if info.real_id is None
        ]

        result: list[ConversationSummary] = []
        seen: set[str] = set()
        for summary in summaries:
            if summary.real_id is not None:
                if summary.real_id in seen:
                    continue
                seen.add(summary.real_id)
            info = by_real_id.get(summary.real_id) if summary.real_id is not None else None
            name = info.name if info is not None else None
            result.append(
                replace(
                    summary,
                    adopted_name=name,
                    name=name,
                    pending=False,
                    busy=self._session_busy(conversation_id, name),
                    is_active=name is not None and name == active_name,
                )
            )
        return drafts + result

    async def resolve_target(
        self, conversation_id: ConversationKey, target: str
    ) -> SessionInfo:
        """Resolve a handle or ``ses_`` id to its bot session (R-SESS-04).

        A target starting with ``ses_`` is matched by ``real_id``; anything else
        is a session handle matched by ``name``. Unknown targets raise
        :class:`SessionNotFoundError` so the transport maps them to ``404``.
        """
        stored = await self._session_store.list_sessions(conversation_id)
        if target.startswith("ses_"):
            match = next((s for s in stored if s.real_id == target), None)
        else:
            match = next((s for s in stored if s.name == target), None)
        if match is None:
            raise SessionNotFoundError(target)
        return match

    async def open(self, conversation_id: ConversationKey, target: str, title: str) -> str:
        """Activate a conversation by handle OR ``ses_`` id (R-SESS-04).

        A ``ses_`` id is adopted first when it is new (compat with the previous
        real-id flow); a handle must already exist. Returns the active name.
        """
        if target.startswith("ses_"):
            if not is_valid_real_id(target):
                raise InvalidSessionIdError(target)

            stored = await self._session_store.list_sessions(conversation_id)
            existing = next((s for s in stored if s.real_id == target), None)
            if existing is not None:
                await self._session_service.switch(conversation_id, existing.name)
                return existing.name

            name = _unique_name(_slugify(title, target), {s.name for s in stored})
            await self._session_service.adopt(conversation_id, target, name)
            return name

        resolved = await self.resolve_target(conversation_id, target)
        await self._session_service.switch(conversation_id, resolved.name)
        return resolved.name

    async def messages(
        self,
        conversation_id: ConversationKey,
        target: str,
        limit: int = 50,
        before: int | None = None,
    ) -> list[Message]:
        """Load messages by handle or ``ses_`` id (R-SESS-04).

        A ``ses_`` id is read directly (compat with raw history reads). A handle
        is resolved through the store; a draft with no ``real_id`` returns
        ``[]`` — an empty conversation is legitimate, never ``503``. A real
        history outage still surfaces as a typed error (``503``).

        R-CONV-07: a dead history source must surface as a typed failure, never
        as a misleading empty list; a programming error above this layer is left
        untouched so the transport maps it to ``500`` (O9).
        """
        if is_valid_real_id(target):
            real_id = target
        else:
            session = await self.resolve_target(conversation_id, target)
            if session.real_id is None:
                return []
            real_id = session.real_id

        try:
            return await self._agent_sessions.get_messages(
                real_id, limit=limit, before=before
            )
        except ConversationHistoryError:
            raise
        except Exception as exc:
            log_exception(
                "conversation_messages_failed",
                module=__name__,
                level=logging.WARNING,
                error_type=type(exc).__name__,
            )
            raise ConversationHistoryError(str(exc)) from exc
