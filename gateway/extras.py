"""Telegram-only extras served by the in-process adapter (R-TG-03).

A handful of Telegram capabilities have NO ``/v1`` endpoint: voice
transcription, ``/pr``, ``/update``, the ``/new`` session reset, the health
connectivity probe and the project (``/wdir``) presets. Rather than inventing
HTTP routes, they live here as a frontend-specific Protocol implemented ONLY by
:class:`gateway.in_process.InProcessGateway`; ``HttpGateway`` answers
``GatewayUnsupportedError``.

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

    async def transcribe(self, audio_path: str) -> str | None: ...

    def new_branch_name(self, title: str) -> str: ...

    async def create_pull_request(
        self, title: str, branch_name: str | None = None
    ) -> PullRequestOutcome: ...

    async def trigger_update(self) -> None: ...

    async def reset_active_session(self) -> str: ...

    async def health_probe(self) -> dto.HealthSnapshotOut: ...

    async def wdir_list(self) -> Any: ...

    async def wdir_switch(self, query: str) -> Any: ...


__all__ = ["PullRequestOutcome", "TelegramExtras"]
