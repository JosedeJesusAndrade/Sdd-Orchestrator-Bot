"""Telegram extras Protocol (R-TG-03).

Core-backed extras (voice transcription, ``/pr``, ``/new`` reset, health
snapshot and ``/wdir`` presets) are exposed under ``/v1``; local-only operations
(``/update``) stay in-process. Handlers depend on this Protocol, never on a
concrete adapter. Audio travels as bytes (upload) rather than a shared local
path; ``new_branch_name`` is async so an HTTP adapter can request it remotely.

This module is intentionally dependency-light (stdlib + typing) so a handler may
import it at runtime without dragging in ``api``/``services``: the ``dto`` hints
are string annotations resolved only by a type checker.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from gateway import dto


@dataclass(frozen=True)
class PullRequestOutcome:
    """A frontend-neutral ``/pr`` result (never leaks the service exception types).

    ``created`` marks a successful PR; ``nothing_to_commit`` is the benign
    "working tree clean" case; otherwise ``error_stage``/``error_detail`` carry
    the typed failure so the view can pick the matching copy.
    """

    created: bool = False
    nothing_to_commit: bool = False
    title: str = ""
    url: str | None = None
    output: str = ""
    branch_name: str | None = None
    error_stage: str | None = None
    error_detail: str = ""


class TelegramExtras(Protocol):
    """Capabilities exclusive to the Telegram in-process adapter."""

    async def transcribe(
        self, audio: bytes, filename: str = "audio.ogg"
    ) -> str | None: ...

    async def new_branch_name(self, title: str) -> str: ...

    async def create_pull_request(
        self, title: str, branch_name: str | None = None
    ) -> PullRequestOutcome: ...

    async def trigger_update(self) -> None: ...

    async def reset_active_session(self) -> str: ...

    async def health_probe(self) -> dto.HealthSnapshotOut: ...

    async def wdir_list(self) -> Any: ...

    async def wdir_switch(self, query: str) -> Any: ...


__all__ = ["PullRequestOutcome", "TelegramExtras"]
