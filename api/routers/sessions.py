"""Session router (task 5.2 / R-CONV-06).

CRUD + discover/adopt over ``SessionService``. These are secondary/debug
resources: the APK's main flow uses ``/v1/sidebar`` (R-CONV-06).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from api.deps import ClientIdentity, get_core, get_session_conv_index, require_client
from api.errors import ApiError
from api.permission_presenter import SessionConvIndex
from api.schemas import (
    AdoptSessionResponse,
    DeleteSessionResponse,
    DiscoveredSessionOut,
    SessionAdoptRequest,
    SessionCreateRequest,
    SessionDetailsOut,
    SessionInfoOut,
    SessionListSnapshotOut,
)
from api.validators import require_valid_real_id
from services.composition import CoreStack
from services.session_service import InvalidSessionNameError, is_valid_session_name

router = APIRouter()


def _require_valid_session_name(name: str) -> None:
    """Reject a session name that fails the shared adopt/create rule (422)."""
    if not is_valid_session_name(name):
        raise InvalidSessionNameError(name)


@router.get("/sessions/discover", response_model=list[DiscoveredSessionOut])
async def discover_sessions(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> list[DiscoveredSessionOut]:
    """List every OpenCode session annotated with its adoption status."""
    discovered = await core.session_service.discover(identity.cid)
    return [DiscoveredSessionOut.from_core(item) for item in discovered]


@router.post("/sessions/adopt", response_model=AdoptSessionResponse)
async def adopt_session(
    body: SessionAdoptRequest,
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    index: Annotated[SessionConvIndex, Depends(get_session_conv_index)],
) -> AdoptSessionResponse:
    """Adopt an existing OpenCode session under a bot-managed name."""
    require_valid_real_id(body.real_id)
    _require_valid_session_name(body.name)
    await core.session_service.adopt(identity.cid, body.real_id, body.name)
    # Register ownership so the permissions listing/reply share ONE source (O4).
    index.register(body.real_id, identity.cid)
    return AdoptSessionResponse(
        adopted=True, name=body.name, real_id=body.real_id
    )


@router.get("/sessions", response_model=SessionListSnapshotOut)
async def list_sessions(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> SessionListSnapshotOut:
    """Return bot sessions plus the not-yet-adopted OpenCode sessions."""
    snapshot = await core.session_service.list_with_discovered(identity.cid)
    return SessionListSnapshotOut.from_core(snapshot)


@router.post("/sessions", response_model=SessionInfoOut, status_code=201)
async def create_session(
    body: SessionCreateRequest,
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    index: Annotated[SessionConvIndex, Depends(get_session_conv_index)],
) -> SessionInfoOut:
    """Create a named session and activate it."""
    if body.name is None:
        raise ApiError(422, "invalid_request", "validation", "session name is required")
    _require_valid_session_name(body.name)
    session = await core.session_service.create(identity.cid, body.name)
    if session.real_id:
        index.register(session.real_id, identity.cid)
    return SessionInfoOut.from_core(session)


@router.get("/sessions/{name}", response_model=SessionDetailsOut)
async def get_session(
    name: str,
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> SessionDetailsOut:
    """Return the raw details of the named (or default) session."""
    details = await core.session_service.get_info(identity.cid, name)
    return SessionDetailsOut.from_core(details)


@router.post("/sessions/{name}/switch", response_model=SessionInfoOut)
async def switch_session(
    name: str,
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    index: Annotated[SessionConvIndex, Depends(get_session_conv_index)],
) -> SessionInfoOut:
    """Switch the active session to ``name``."""
    session = await core.session_service.switch(identity.cid, name)
    if session.real_id:
        index.register(session.real_id, identity.cid)
    return SessionInfoOut.from_core(session)


@router.delete("/sessions/{name}", response_model=DeleteSessionResponse)
async def delete_session(
    name: str,
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> DeleteSessionResponse:
    """Remove the bot session record; the OpenCode history is always kept."""
    outcome = await core.session_service.delete(identity.cid, name)
    return DeleteSessionResponse(
        deleted_name=outcome.deleted_name,
        opencode_kept=outcome.opencode_kept,
        opencode_id=outcome.opencode_id,
    )
