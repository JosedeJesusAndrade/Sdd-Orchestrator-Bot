"""Model catalog + selection router (task 5.7 / R-MODEL-01/02)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from api.deps import ClientIdentity, get_core, require_client
from api.schemas import (
    ModelCatalogSnapshotOut,
    ModelCurrentResponse,
    ModelSelectRequest,
)
from services.composition import CoreStack

router = APIRouter()


@router.get("/models", response_model=ModelCatalogSnapshotOut)
async def list_models(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> ModelCatalogSnapshotOut:
    """Return the grouped model catalog snapshot for this conversation."""
    snapshot = await core.model_catalog.list(identity.cid)
    return ModelCatalogSnapshotOut.from_core(snapshot)


@router.put("/models/current", response_model=ModelCurrentResponse)
async def set_current_model(
    body: ModelSelectRequest,
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> ModelCurrentResponse:
    """Persist through settings; alias resolution + catalog validation live there (O1)."""
    stored = await core.settings_service.set(identity.cid, "model", body.model)
    return ModelCurrentResponse(model=str(stored))
