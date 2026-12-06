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
    """Return the on-demand status snapshot for the authenticated conversation.

    The capacity fields reflect the EFFECTIVE policy (R-CLI-02): ``backend``
    comes from the core stack, ``parallel``/``max_concurrent_turns`` from the
    active ``PromptService`` (``server`` honors the configured limit, ``cli`` is
    serial with limit 1). Fakes without these attributes fall back to the safe
    ``server``/``True``/``3`` defaults.
    """
    snapshot = await core.status_service.snapshot(identity.cid)
    out = StatusSnapshotOut.from_core(snapshot)
    out.backend = str(getattr(core, "backend", "server"))
    service = getattr(core, "prompt_service", None)
    out.parallel = bool(getattr(service, "parallel_enabled", True))
    out.max_concurrent_turns = int(getattr(service, "max_concurrent_turns", 3))
    return out
