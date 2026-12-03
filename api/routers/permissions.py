"""Permissions router (task 5.6 / R-PERM-02/03/05).

``POST /v1/permissions/{id}/reply`` delegates to ``resolve_from_ui`` and is
explicit about an unknown/already-resolved id (``accepted:false``).
``GET /v1/permissions`` recovers the still-open requests for the authenticated
conversation so a client that reconnected can answer them.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from api.deps import (
    ClientIdentity,
    get_core,
    get_session_conv_index,
    require_client,
)
from api.permission_presenter import SessionConvIndex
from api.schemas import (
    PermissionListResponse,
    PermissionReplyRequest,
    PermissionReplyResponse,
    PermissionRequestOut,
)
from services.composition import CoreStack
from services.permissions import PermissionDecision

router = APIRouter()


@router.post("/permissions/{request_id}/reply", response_model=PermissionReplyResponse)
async def reply_permission(
    request_id: str,
    body: PermissionReplyRequest,
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    index: Annotated[SessionConvIndex, Depends(get_session_conv_index)],
) -> PermissionReplyResponse:
    """Resolve a pending permission owned by the caller (O3); else ``accepted:false``."""
    permission_router = core.permission_router
    if permission_router is None:
        return PermissionReplyResponse(accepted=False)
    request = next(
        (item for item in permission_router.pending_requests() if item.id == request_id),
        None,
    )
    # Same ownership source as the listing (O4); an unknown or foreign request is
    # never resolved, so per-device isolation holds on reply too (R-AUTH-05).
    if request is None or not index.owns(request.session_id, identity.cid):
        return PermissionReplyResponse(accepted=False)
    decision = PermissionDecision(reply=body.reply)
    accepted = await permission_router.resolve_from_ui(request_id, decision)
    return PermissionReplyResponse(accepted=accepted)


@router.get("/permissions", response_model=PermissionListResponse)
async def list_permissions(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    index: Annotated[SessionConvIndex, Depends(get_session_conv_index)],
) -> PermissionListResponse:
    """Return the open requests that belong to the caller's sessions (G5)."""
    permission_router = core.permission_router
    if permission_router is None:
        return PermissionListResponse(requests=[])

    pending = [
        request
        for request in permission_router.pending_requests()
        if index.owns(request.session_id, identity.cid)
    ]
    return PermissionListResponse(
        requests=[PermissionRequestOut.from_core(request) for request in pending]
    )
