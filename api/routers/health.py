"""Health and readiness routers (task 8.5 / R-OBS-05 / R-AUTH-06).

``GET /v1/health`` is OPEN: it answers process liveness only (``status``,
``uptime``, ``version``) and never touches auth, the engine or the store, so a
load balancer or the APK can probe it without a token. ``GET /v1/ready`` is
PROTECTED (Bearer): it reports whether the engine is healthy, the store is
readable and ``API_ENABLED`` is on, degrading to ``503`` with a JSON breakdown
without ever downing ``/health`` (D-SPEC-01).
"""

from __future__ import annotations

import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from api.config import ApiSettings
from api.deps import ClientIdentity, get_core, get_settings, require_client
from api.schemas import LivenessOut, ReadinessOut
from services.composition import CoreStack

router = APIRouter()

_JSON_MEDIA_TYPE = "application/json; charset=utf-8"


@router.get("/health", response_model=LivenessOut)
async def health(core: Annotated[CoreStack, Depends(get_core)]) -> LivenessOut:
    """Return process liveness (open, no auth, no dependencies touched)."""
    return LivenessOut(status="ok", uptime=_uptime(core), version=_version(core))


@router.get("/ready", response_model=ReadinessOut)
async def ready(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
) -> ReadinessOut | JSONResponse:
    """Return readiness: engine healthy + store readable + API enabled."""
    engine_healthy = await _engine_healthy(core)
    store_readable = await _store_readable(core, str(identity.cid))
    api_enabled = settings.enabled
    snapshot = ReadinessOut(
        ready=engine_healthy and store_readable and api_enabled,
        engine_healthy=engine_healthy,
        store_readable=store_readable,
        api_enabled=api_enabled,
    )
    if not snapshot.ready:
        return JSONResponse(
            status_code=503,
            content=snapshot.model_dump(),
            media_type=_JSON_MEDIA_TYPE,
        )
    return snapshot


def _uptime(core: CoreStack) -> int:
    """Seconds since process start, using the core's public ``start_time``."""
    start = core.start_time
    if isinstance(start, (int, float)):
        return int(time.time() - start)
    return 0


def _version(core: CoreStack) -> str:
    """Read the version through the PUBLIC ``HealthService.version`` seam (O7).

    Avoids reaching into the private ``_read_version`` and never touches the
    store/engine deps, so ``/v1/health`` stays open and dependency-free.
    """
    value = getattr(getattr(core, "health_service", None), "version", None)
    if isinstance(value, str):
        return value
    return "?"


async def _engine_healthy(core: CoreStack) -> bool:
    """Probe the OpenCode server when one is configured; CLI mode is healthy."""
    client = getattr(core, "server_client", None)
    if client is None:
        return True
    probe = getattr(client, "health", None)
    if not callable(probe):
        return True
    try:
        result: Any = await probe()
    except Exception:
        return False
    return bool(result)


async def _store_readable(core: CoreStack, conversation: str) -> bool:
    """Read one value from the session store; a raised error means unreadable."""
    store = getattr(core, "session_store", None)
    if store is None:
        return True
    reader = getattr(store, "get_active_session", None)
    if not callable(reader):
        return True
    try:
        await reader(conversation)
    except Exception:
        return False
    return True
