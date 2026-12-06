"""Prometheus metrics endpoint (task 8.5 / R-OBS-04 / R-AUTH-06).

``GET /metrics`` is PROTECTED (Bearer) and returns the ``MetricsRegistry`` text
document with the Prometheus media type. It is intentionally mounted at the app
root (not under ``/v1``): the Prometheus scrape path is a fixed, conventional
location, and the endpoint carries no business logic.

The ``active_turns`` gauge is a PULL metric: it is read from the core at scrape
time (``PromptService.total_active_turns()``) so it counts turns started by ANY
frontend, not only API turns. Rejections (``turn_rejections_total``) and the
effective ``concurrency_limit`` remain push/set values.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse

from api.deps import ClientIdentity, get_core, get_metrics, require_client
from api.metrics import MetricsRegistry
from services.composition import CoreStack

router = APIRouter()

_PROMETHEUS_MEDIA_TYPE = "text/plain; version=0.0.4"


@router.get("/metrics", response_class=PlainTextResponse)
async def metrics(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    registry: Annotated[MetricsRegistry, Depends(get_metrics)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> PlainTextResponse:
    """Return the Prometheus text exposition of every registry metric."""
    del identity  # auth is the dependency's job; the value is not needed here.
    service = getattr(core, "prompt_service", None)
    counter = getattr(service, "total_active_turns", None)
    if callable(counter):
        registry.set_active_turns(float(counter()))
    return PlainTextResponse(registry.render(), media_type=_PROMETHEUS_MEDIA_TYPE)
