"""Settings router (task 5.9 / R-SETTINGS-01)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from api.deps import ClientIdentity, get_core, require_client
from api.errors import ApiError
from api.schemas import ChatSettingsOut, SettingUpdateRequest, SettingUpdateResponse
from services.composition import CoreStack
from services.settings_service import SETTINGS_KEYS

router = APIRouter()


def _as_raw(value: object) -> str:
    """Render a JSON scalar as the string ``SettingsService.set`` expects."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        raise ApiError(422, "invalid_request", "validation", "boolean setting values are invalid")
    if isinstance(value, (int, float)):
        return str(value)
    raise ApiError(422, "invalid_request", "validation", "setting value must be a scalar")


@router.get("/settings", response_model=ChatSettingsOut)
async def get_settings_route(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> ChatSettingsOut:
    """Return the effective per-chat settings with defaults applied."""
    settings = await core.settings_service.get(identity.cid)
    return ChatSettingsOut.from_core(settings)


@router.put("/settings/{key}", response_model=SettingUpdateResponse)
async def update_setting(
    key: str,
    body: SettingUpdateRequest,
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> SettingUpdateResponse:
    """Validate and persist one setting; typed failures map to ``422``."""
    # O12 (intentional defense-in-depth): this edge guard and
    # ``SettingsService._ensure_known`` share the SAME ``SETTINGS_KEYS`` constant,
    # so the rule cannot diverge. The service remains the single owner of the
    # check; this only rejects before the call for a consistent 422 shape (F5).
    if key not in SETTINGS_KEYS:
        raise ApiError(422, "invalid_value", "settings", f"unknown setting: {key}")
    stored = await core.settings_service.set(identity.cid, key, _as_raw(body.value))
    return SettingUpdateResponse(key=key, value=stored)
