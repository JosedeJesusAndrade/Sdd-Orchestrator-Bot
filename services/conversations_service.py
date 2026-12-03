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
from services.session_store import SessionStore
from utils.logging import log_exception

if TYPE_CHECKING:
    from services.conversation import ConversationKey
    from services.effective_workdir import EffectiveWorkdir
    from services.prompt_service import PromptService

_SLUG_MAX_LENGTH = 30
_DEFAULT_PROFILE_NAME = "Local"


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
            self._prompt_service.is_running(conversation_id)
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
        )

    async def list_conversations(
        self, conversation_id: ConversationKey
    ) -> list[ConversationSummary]:
        """List root conversations, annotated with adoption/active state."""
        directory: str | None = None
        if self._effective_workdir is not None:
            directory = str((await self._effective_workdir.resolve(conversation_id)).path)

        try:
            summaries = await self._agent_sessions.list_sessions(directory=directory)
            stored = await self._session_store.list_sessions(conversation_id)
        except Exception as exc:
            raise ConversationHistoryError(str(exc)) from exc

        active_name = next((s.name for s in stored if s.is_active), None)
        by_real_id = {s.real_id: s for s in stored if s.real_id}

        result: list[ConversationSummary] = []
        for summary in summaries:
            info = by_real_id.get(summary.real_id)
            result.append(
                replace(
                    summary,
                    adopted_name=info.name if info is not None else None,
                    is_active=info is not None and info.name == active_name,
                )
            )
        return result

    async def open(self, conversation_id: ConversationKey, real_id: str, title: str) -> str:
        """Activate a conversation, adopting it first when it is new.

        Returns the bot session name that is now active.
        """
        if not is_valid_real_id(real_id):
            raise InvalidSessionIdError(real_id)

        stored = await self._session_store.list_sessions(conversation_id)
        existing = next((s for s in stored if s.real_id == real_id), None)
        if existing is not None:
            await self._session_service.switch(conversation_id, existing.name)
            return existing.name

        name = _unique_name(_slugify(title, real_id), {s.name for s in stored})
        await self._session_service.adopt(conversation_id, real_id, name)
        return name

    async def messages(
        self, real_id: str, limit: int = 50, before: int | None = None
    ) -> list[Message]:
        """Load a page of messages, wrapping history outages in a typed error.

        R-CONV-07: a dead history source must surface as a typed failure (the
        transport maps it to ``503``), never as a misleading empty list. This is
        the seam that decides what counts as a history outage, mirroring
        :meth:`list_conversations`; a programming error above this layer is left
        untouched so the transport maps it to ``500`` (O9).
        """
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
