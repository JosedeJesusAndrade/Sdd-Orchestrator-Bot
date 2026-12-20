"""API permission presenter + session→conversation index (task 6.2).

The core ``PermissionRouter`` broadcasts every request to all registered
presenters and waits for the first decision. The API presenter does not render a
dialog: it emits ``permission.asked`` to the owning conversation's sink so the
APK can answer out-of-band via ``POST /v1/permissions/{id}/reply`` (or recover it
via ``GET /v1/permissions`` after a reconnect, R-PERM-03). When the decision
lands it emits ``permission.resolved`` on the same sink (R-PERM-04).

Routing problem: ``PermissionRequest`` carries a ``session_id`` but the sink is
keyed by ``ConversationKey``. :class:`SessionConvIndex` is the lookup table the
router/prompt path fills (``session_id -> api:{client_id}``) so the presenter can
find the right stream. A session that is not in the index belongs to another
frontend (e.g. Telegram) or is unknown, so the presenter stays silent instead of
leaking a request into the wrong conversation.

This module is transport-only: it never imports FastAPI/PTB/Flet.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

from api.metrics import MetricsRegistry
from api.sse import EventBroker
from services.conversation import ConversationKey
from services.permissions import PermissionDecision, PermissionRequest
from utils.logging import get_module_logger

logger = get_module_logger(__name__)

#: Bound the metadata summary rendered into the event payload.
_SUMMARY_LIMIT = 200


class SessionConvIndex:
    """Map ``session_id -> conversation_key`` so events reach the right sink."""

    def __init__(self) -> None:
        self._by_session: dict[str, ConversationKey] = {}

    def register(self, session_id: str, conversation: ConversationKey) -> None:
        """Associate ``session_id`` with its owning conversation."""
        if not session_id:
            return
        self._by_session[session_id] = conversation

    def get(self, session_id: str) -> ConversationKey | None:
        """Return the conversation that owns ``session_id`` (or ``None``)."""
        return self._by_session.get(session_id)

    def owns(self, session_id: str, conversation: ConversationKey) -> bool:
        """Whether ``conversation`` owns ``session_id`` (single ownership check).

        Used by both ``GET /v1/permissions`` and the reply path so listing and
        resolving can never disagree about per-device isolation (O3/O4).
        """
        return self._by_session.get(session_id) == conversation

    def forget(self, session_id: str) -> None:
        """Drop a stale mapping (best-effort; never raises)."""
        self._by_session.pop(session_id, None)

    def __len__(self) -> int:
        return len(self._by_session)


def _summary_text(metadata: Mapping[str, Any]) -> str:
    """Build a short, non-secret summary of a request's metadata."""
    parts: list[str] = []
    command = metadata.get("command")
    if isinstance(command, str) and command.strip():
        parts.append(command.strip())
    for key in ("path", "description", "title"):
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            parts.append(f"{key}: {value.strip()}")
    return "; ".join(parts)[:_SUMMARY_LIMIT]


def _agent_text(metadata: Mapping[str, Any]) -> str | None:
    agent = metadata.get("agent")
    return agent if isinstance(agent, str) and agent else None


def resolved_via(decision: PermissionDecision) -> str:
    """Derive the ``via`` label from a decision's flags (R-PERM-04/05)."""
    if decision.turn_ended:
        return "turn_ended"
    if decision.timed_out:
        return "timeout"
    if decision.cancelled:
        return "cancel"
    return "ui"


class ApiPermissionPresenter:
    """A ``PermissionPresenter`` that emits ``permission.*`` to the SSE sink."""

    def __init__(
        self,
        broker: EventBroker,
        index: SessionConvIndex,
        *,
        metrics: MetricsRegistry | None = None,
    ) -> None:
        self._broker = broker
        self._index = index
        self._metrics = metrics
        #: request_id -> (conversation, session_id) remembered from ``show`` so
        #: ``resolve`` can route the outcome without seeing the request again.
        self._routes: dict[str, tuple[ConversationKey, str]] = {}
        #: request_id -> monotonic timestamp captured at ``show`` for latency.
        self._started: dict[str, float] = {}

    async def show(self, request: PermissionRequest) -> None:
        """Emit ``permission.asked`` on the owning conversation's stream."""
        conversation = self._index.get(request.session_id)
        if conversation is None:
            # Not an API-owned session (or not yet indexed): do not leak the
            # request into an unrelated stream.
            logger.debug(
                "Permission presenter show skipped: unknown session",
                extra={
                    "event": "permission_presenter_show_skipped",
                    "presenter": "api",
                    "request_id": request.id,
                    "session_id": request.session_id,
                },
            )
            return

        self._routes[request.id] = (conversation, request.session_id)
        sink = await self._broker.asink_for(str(conversation))
        sink.append(
            "permission.asked",
            {
                "request_id": request.id,
                "permission": request.permission,
                "patterns": list(request.patterns),
                "agent": _agent_text(request.metadata),
                "metadata_summary": _summary_text(request.metadata),
            },
            session_id=request.session_id,
        )
        if self._metrics is not None:
            self._metrics.permission_requests_total.inc()
            self._started[request.id] = time.monotonic()

    async def resolve(self, request_id: str, decision: PermissionDecision) -> None:
        """Emit ``permission.resolved`` on the stream that showed the request."""
        route = self._routes.pop(request_id, None)
        if route is None:
            logger.debug(
                "Permission presenter resolve skipped: unknown request",
                extra={
                    "event": "permission_presenter_resolve_skipped",
                    "presenter": "api",
                    "request_id": request_id,
                },
            )
            return

        conversation, session_id = route
        sink = await self._broker.asink_for(str(conversation))
        sink.append(
            "permission.resolved",
            {
                "request_id": request_id,
                "reply": decision.reply,
                "timed_out": decision.timed_out,
                "via": resolved_via(decision),
            },
            session_id=session_id,
        )
        if self._metrics is not None:
            started = self._started.pop(request_id, None)
            if started is not None:
                self._metrics.permission_latency_seconds.observe(time.monotonic() - started)
