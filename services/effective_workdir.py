"""Single source of truth for the *effective* workdir of a conversation.

Before this module the workdir was triple-sourced: ``core_config.OPENCODE_WORKDIR``
(the env default), the per-chat ``settings["workdir"]`` mirror and
``WorkdirService``'s exploration root. That made switching workdir cosmetic for
history, prompts and status.

:class:`EffectiveWorkdir` resolves ONE path per conversation using a strict
precedence and is injected into the four consumers (``PromptService``,
``ConversationsService``, ``StatusService`` and ``SessionService``). It never
writes anything: ``SettingsService.set("workdir")`` -> ``WorkdirService.select``
remains the only writer.

The module is also the FACADE for the two environment tokens: it is the only
module under ``services/`` allowed to reference
``core_config.OPENCODE_WORKDIR``/``core_config.BASE_DIR``. Everyone else imports
:func:`env_fallback_workdir` / :func:`project_root` from here.

The facade exposes LAZY functions only (orthogonalization F1): a module-level
constant would freeze the env value at import time and defeat the ``/wdir``
characterization tests, which monkeypatch ``core_config.OPENCODE_WORKDIR`` after
import. One mechanism, one source of truth.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import core_config
from utils.logging import get_module_logger, log_exception

if TYPE_CHECKING:
    from services.agent_sessions import SessionCatalog
    from services.conversation import ConversationKey
    from services.session_store import SessionInfo

logger = get_module_logger(__name__)


def env_fallback_workdir() -> Path:
    """Read the env-derived fallback LAZILY as a ``Path``.

    Called at use time so the legacy ``WorkdirService(root=None)`` seam honors
    tests that monkeypatch ``core_config.OPENCODE_WORKDIR`` *after* import;
    composition calls it too, then injects the value into
    :class:`EffectiveWorkdir`. Keeping the token here preserves the P3 boundary
    gate: only this module may reference it.
    """
    return Path(core_config.OPENCODE_WORKDIR)


def project_root() -> Path:
    """Read the project root (the old ``core_config.BASE_DIR``) LAZILY."""
    return Path(core_config.BASE_DIR)


class WorkdirSource(StrEnum):
    """Where the resolved workdir came from (diagnostics for the UI)."""

    SETTING = "setting"
    ACTIVE_SESSION = "active_session"
    ENV_FALLBACK = "env_fallback"


@dataclass(frozen=True)
class WorkdirResolution:
    """One resolved workdir plus its provenance.

    ``mismatch`` is true only when a ``settings["workdir"]`` and a *different*
    active-session directory both exist (the setting wins).
    """

    path: Path
    source: WorkdirSource
    mismatch: bool


class WorkdirSettingsReader(Protocol):
    """Minimal read port the resolver needs (``SessionStore`` satisfies it).

    Distinct from ``workdir_service.WorkdirStore``: this one is READ-ONLY
    (chat settings + active session) while the service protocol also writes.
    """

    async def get_chat_setting(
        self, conversation_id: ConversationKey, key: str, default: Any = None
    ) -> Any: ...

    async def get_active_session(self, conversation_id: ConversationKey) -> SessionInfo | None: ...

    async def get_session(
        self, conversation_id: ConversationKey, name: str
    ) -> SessionInfo | None: ...


class EffectiveWorkdir:
    """Resolve the workdir for a conversation by precedence.

    Order (first non-empty wins):
      1. ``settings["workdir"]`` (read RAW — never through a defaulted accessor,
         which would inject the env fallback and hide the other levels).
      2. The active bot session's bound OpenCode session ``directory``.
      3. The env-derived default (``env_fallback_workdir()``).

    A relative or empty setting is ignored. Paths are normalized (``..``
    collapsed) and must be absolute.
    """

    def __init__(
        self,
        store: WorkdirSettingsReader,
        catalog: SessionCatalog,
        fallback: Path,
    ) -> None:
        self._store = store
        self._catalog = catalog
        self._fallback = fallback
        # Last mismatch LOGGED per conversation, keyed by the setting+active
        # paths. One request evaluates the resolver several times (pre-send
        # reconcile, execution, status/history): the same divergence must not
        # spam one line per evaluation. Re-armed only when it changes.
        self._last_mismatch: dict[ConversationKey, tuple[str, str]] = {}

    @property
    def fallback(self) -> Path:
        """The env-derived default (so composition never touches the token)."""
        return self._fallback

    async def resolve(self, key: ConversationKey) -> WorkdirResolution:
        """Return the effective workdir for the ACTIVE session of ``key``."""
        session = await self._store.get_active_session(key)
        return await self._resolve(key, session)

    async def resolve_for(
        self, key: ConversationKey, session_name: str
    ) -> WorkdirResolution:
        """Return the workdir for the NAMED session, not the ``active`` one.

        Used to attribute a turn to its ORIGIN session (R-TURN-03/04): the
        client-level ``settings["workdir"]`` still wins; the fallback is the
        named session's bound directory, then the env default.
        """
        session = await self._store.get_session(key, session_name)
        return await self._resolve(key, session)

    async def _resolve(
        self, key: ConversationKey, session: SessionInfo | None
    ) -> WorkdirResolution:
        """Precedence resolver shared by :meth:`resolve` / :meth:`resolve_for`."""
        active_directory = await self._session_directory(session)

        raw_setting = await self._store.get_chat_setting(key, "workdir", None)
        setting_path = self._normalize(raw_setting)
        if setting_path is not None:
            mismatch = active_directory is not None and not self._same_path(
                setting_path, active_directory
            )
            if mismatch and active_directory is not None:
                # LOG ONCE per (key + paths). The resolver itself can be
                # evaluated several times per request; re-logging the identical
                # divergence only adds noise (the log analysis counted ×3 per
                # action). A changed/cleared mismatch re-arms the warning.
                signature = (str(setting_path), str(active_directory))
                if self._last_mismatch.get(key) != signature:
                    self._last_mismatch[key] = signature
                    logger.warning(
                        "Workdir setting diverges from the active session directory",
                        extra={
                            "event": "workdir_mismatch",
                            "setting_workdir": str(setting_path),
                            "active_session_workdir": str(active_directory),
                        },
                    )
            else:
                self._last_mismatch.pop(key, None)
            return WorkdirResolution(
                path=setting_path,
                source=WorkdirSource.SETTING,
                mismatch=mismatch,
            )

        if active_directory is not None:
            return WorkdirResolution(
                path=active_directory,
                source=WorkdirSource.ACTIVE_SESSION,
                mismatch=False,
            )

        return WorkdirResolution(
            path=self._fallback,
            source=WorkdirSource.ENV_FALLBACK,
            mismatch=False,
        )

    async def _session_directory(self, session: SessionInfo | None) -> Path | None:
        """Return the given session's bound directory, or ``None``."""
        if session is None or not session.real_id:
            return None
        try:
            summary = await self._catalog.get_session(session.real_id)
        except Exception:
            # A history-catalog failure must not break prompts/config: the
            # resolver simply skips level 2 and falls through.
            log_exception(
                "workdir_active_session_lookup_failed",
                module=__name__,
                level=logging.DEBUG,
                real_id=session.real_id,
            )
            return None
        if summary is None:
            return None
        return self._normalize(summary.directory)

    @staticmethod
    def _normalize(raw: object) -> Path | None:
        """Normalize an absolute path string, or return ``None`` when unusable."""
        if not isinstance(raw, str):
            return None
        text = raw.strip()
        if not text:
            return None
        path = Path(os.path.normpath(text))
        return path if path.is_absolute() else None

    @staticmethod
    def _same_path(left: Path, right: Path) -> bool:
        """Compare paths case-insensitively on Windows, exactly on POSIX."""
        return os.path.normcase(str(left)) == os.path.normcase(str(right))
