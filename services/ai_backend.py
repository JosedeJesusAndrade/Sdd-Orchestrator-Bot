"""AIBackend Protocol — structural subtyping for AI execution backends.

Any object with an async execute() method matching this signature
IS an AIBackend. No inheritance needed. Supports:
  - OpenCodeCLIBackend (subprocess)
  - ClaudeAPIBackend (HTTP)
  - OllamaBackend (local HTTP)
  - MockAIBackend (testing)
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass
class AIBackendResult:
    """Unified result from any AI backend."""

    stdout: str = ""
    stderr: str = ""
    returncode: int = 0
    cancelled: bool = False
    timed_out: bool = False
    session_id: str | None = None
    #: True when this turn produced a permission decision the server NEVER
    #: accepted. The decision was not applied, so a frontend must say so
    #: explicitly instead of rendering a silent success.
    permission_reply_not_accepted: bool = False


@runtime_checkable
class AIBackend(Protocol):
    """Protocol for AI execution backends."""

    #: True when ``execute`` can push incremental text via ``on_progress``.
    #: PromptService keeps its elapsed-time ticker only when this is False.
    supports_live_progress: bool

    async def execute(
        self,
        prompt: str,
        model: str,
        session_id: str | None,
        agent: str | None = None,
        workdir: str | None = None,
        source_label: str = "",
        timeout: float | None = None,
        on_progress: Callable[[str], Awaitable[None]] | None = None,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
    ) -> AIBackendResult:
        """Execute a prompt and return the result.

        Args:
            timeout: Per-call timeout in seconds. ``None`` means "use the
                backend's configured default" (e.g. the constructor timeout).
            on_progress: Optional async callback for incremental output.
                Backends that do not stream (the CLI) accept and ignore it.
            on_delta: Optional async callback for incremental VISIBLE text
                deltas (never reasoning, no tail truncation). Backends that do
                not stream accept and ignore it.
        """
        ...

    def cancel(self) -> None:
        """Cancel the current execution (if any)."""
        ...


@runtime_checkable
class SessionIdSinkBackend(Protocol):
    """Optional capability: report the created session id BEFORE the turn ends.

    ``PromptService`` installs a sink so the id is persisted the instant the
    backend creates (or first learns) it — not only when ``execute`` returns.
    Without this, a turn that is cancelled or abandoned before completion would
    drop the id and the next prompt would start a brand-new OpenCode session.

    Backends that cannot know the id early (or test doubles) simply omit
    ``set_session_id_sink``; ``isinstance`` then skips them.
    """

    def set_session_id_sink(self, sink: Callable[[str], Awaitable[None]] | None) -> None: ...
