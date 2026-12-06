"""Status router (task 5.7 / R-STATUS-01)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from api.deps import ClientIdentity, get_core, require_client
from api.schemas import StatusSnapshotOut
from services.composition import CoreStack
from services.ports import ConcurrencyStatusSource

router = APIRouter()


@router.get("/status", response_model=StatusSnapshotOut)
async def get_status(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> StatusSnapshotOut:
    """Return the on-demand status snapshot for the authenticated conversation.

    The capacity fields reflect the EFFECTIVE policy (R-CLI-02 / R-LIMIT-05):
    ``backend``, ``parallel`` and ``max_concurrent_turns`` are read through the
    narrow :class:`ConcurrencyStatusSource` port (satisfied structurally by
    ``CoreStack``) instead of duck-typing with ``getattr``.
    """
    snapshot = await core.status_service.snapshot(identity.cid)
    out = StatusSnapshotOut.from_core(snapshot)
    capacity: ConcurrencyStatusSource = core
    out.backend = capacity.backend
    out.parallel = capacity.parallel_enabled
    out.max_concurrent_turns = capacity.max_concurrent_turns
    return out
