"""Status router (task 5.7 / R-STATUS-01)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from api.deps import ClientIdentity, get_core, require_client
from api.schemas import StatusSnapshotOut
from services.composition import CoreStack

router = APIRouter()


@router.get("/status", response_model=StatusSnapshotOut)
async def get_status(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> StatusSnapshotOut:
    """Return the on-demand status snapshot for the authenticated conversation."""
    snapshot = await core.status_service.snapshot(identity.cid)
    return StatusSnapshotOut.from_core(snapshot)
