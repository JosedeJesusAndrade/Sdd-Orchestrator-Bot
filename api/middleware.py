"""Request-id + ``http_request`` observability middleware (tasks 8.1 / 8.2).

A pure-ASGI middleware (not ``BaseHTTPMiddleware``) so the request context flows
through the single task chain that Starlette uses to run the route. That matters
for the two guarantees this phase needs:

* ``request_id_var`` / ``client_id_var`` are set BEFORE the app handles the
  request, so a route that calls ``asyncio.create_task`` (the background turn)
  copies the request identity into its own context (R-OBS-01, R-OBS-06).
* Exactly one ``http_request`` line is emitted per request when it finishes,
  carrying method/path/status/duration/client_id and the masked conversation
  (R-OBS-02). The same sample feeds the HTTP metrics (R-OBS-04).

The middleware accepts an inbound ``X-Request-Id`` or mints one with
:func:`utils.logging.new_request_id`. ``client_id`` is only known after auth, so
it is read from the contextvar at completion time (``-`` when unauthenticated).
"""

from __future__ import annotations

import time
from typing import cast

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api.keys import mint_conversation_key
from api.metrics import MetricsRegistry
from utils.logging import (
    client_id_var,
    get_module_logger,
    mask_conversation_key,
    new_request_id,
    request_id_var,
)

logger = get_module_logger(__name__)


class RequestContextMiddleware:
    """Set the request context, emit ``http_request`` and record metrics."""

    def __init__(self, app: ASGIApp, *, metrics: MetricsRegistry) -> None:
        self.app = app
        self.metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = cast(str, scope["method"])
        path = cast(str, scope["path"])
        incoming = Headers(scope=scope).get("x-request-id")
        request_id = incoming if incoming else new_request_id()
        request_token = request_id_var.set(request_id)
        client_token = client_id_var.set("-")
        start = time.perf_counter()
        status = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            duration = time.perf_counter() - start
            client_id = client_id_var.get()
            # Single-source the conversation key with the auth/key minter (O8) so
            # the masked log line can never drift from the real ``api:{id}``.
            conversation = (
                str(mint_conversation_key(client_id))
                if client_id not in {"", "-"}
                else client_id
            )
            logger.info(
                "HTTP request completed",
                extra={
                    "event": "http_request",
                    "method": method,
                    "path": path,
                    "status": status,
                    "duration_ms": round(duration * 1000.0, 2),
                    "client_id": client_id,
                    "chat_id_masked": mask_conversation_key(conversation),
                },
            )
            self.metrics.record_http(method, path, status, duration)
            request_id_var.reset(request_token)
            client_id_var.reset(client_token)
