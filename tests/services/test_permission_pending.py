"""G5 — ``PermissionRouter.pending_requests`` lists only the open requests.

R-CORE-02 / R-PERM-03 / R-PERM-05: pending lists unanswered requests; a
resolved or timed-out request is no longer listed.
"""

from __future__ import annotations

import asyncio
from typing import Any

from services.permission_router import PermissionRouter
from services.permissions import PermissionDecision, PermissionRequest


class _Presenter:
    async def show(self, request: PermissionRequest) -> None:
        return None

    async def resolve(self, request_id: str, decision: PermissionDecision) -> None:
        return None


def _request(request_id: str) -> PermissionRequest:
    return PermissionRequest(
        id=request_id,
        session_id="ses_1",
        permission="bash",
        patterns=("ls",),
        metadata={},
        always=(),
        message_id=None,
        call_id=None,
    )


async def test_pending_requests_lists_open_and_excludes_resolved() -> None:
    router = PermissionRouter([_Presenter()], timeout=5.0)
    task = asyncio.create_task(router.request_permission(_request("req-open")))
    await asyncio.sleep(0)

    assert [request.id for request in router.pending_requests()] == ["req-open"]

    accepted = await router.resolve_from_ui("req-open", PermissionDecision(reply="once"))
    assert accepted is True
    decision: Any = await task
    assert decision.reply == "once"
    assert router.pending_requests() == ()


async def test_pending_requests_excludes_timed_out() -> None:
    router = PermissionRouter([_Presenter()], timeout=0.01)
    task = asyncio.create_task(router.request_permission(_request("req-timeout")))
    await asyncio.sleep(0)

    decision = await task
    assert decision.timed_out is True
    assert router.pending_requests() == ()


async def test_pending_requests_empty_without_requests() -> None:
    router = PermissionRouter([_Presenter()], timeout=5.0)
    assert router.pending_requests() == ()
