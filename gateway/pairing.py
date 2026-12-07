"""Pairing client over ``/v1/pairing*`` (R-FLET-09, R-ID-01).

The first Flet launch turns a short operator-issued code into a durable bearer
token:

* ``POST /v1/pairing/code`` (operator, loopback) — issue a one-time code.
* ``POST /v1/pairing/exchange`` — exchange the code for ``{token, client_id}``.
* ``POST /v1/pairing/revoke`` (operator, loopback) — revoke a device token.

:class:`PairingClient` wraps an ``httpx.AsyncClient`` and, when a
:class:`~gateway.auth.LocalTokenStore` is injected, persists the exchanged
credentials so subsequent launches reuse them. It never imports the API/core or
the engine — only ``gateway.dto``, ``gateway.errors``, ``gateway.auth``, httpx
and stdlib.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

import httpx

from gateway import dto
from gateway.auth import ClientCredentials, LocalTokenStore
from gateway.errors import GatewayTransportError, from_http


def _retry_after(headers: Mapping[str, str]) -> float | None:
    """Parse a ``Retry-After`` header (seconds) when present and numeric."""
    raw = headers.get("Retry-After")
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _error_body(response: httpx.Response) -> dict[str, Any]:
    """Return the JSON error envelope, degrading to a detail string."""
    try:
        parsed: object = response.json()
    except (ValueError, httpx.HTTPError):
        return {"detail": response.text}
    if isinstance(parsed, dict):
        return cast(dict[str, Any], parsed)
    return {"detail": str(parsed)}


def _raise_for(response: httpx.Response) -> None:
    """Raise the matching :class:`~gateway.errors.GatewayError` when not 2xx."""
    if response.is_success:
        return
    raise from_http(
        response.status_code,
        _error_body(response),
        retry_after=_retry_after(response.headers),
    )


class PairingClient:
    """Issue / exchange / revoke device tokens over the ``/v1/pairing`` routes."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        store: LocalTokenStore | None = None,
    ) -> None:
        self._client = client
        self._store = store

    async def request_code(self) -> dto.PairingCodeResponse:
        """Ask the (loopback) operator endpoint for a fresh pairing code."""
        response = await self._post("/v1/pairing/code")
        return dto.PairingCodeResponse.model_validate(response.json())

    async def exchange(self, code: str) -> dto.PairingExchangeResponse:
        """Exchange a one-time code for a bearer token + client id."""
        response = await self._post("/v1/pairing/exchange", json={"code": code})
        return dto.PairingExchangeResponse.model_validate(response.json())

    async def revoke(self, client_id: str) -> dto.RevokeResponse:
        """Revoke a device's token (subsequent ``/v1`` calls return ``401``)."""
        response = await self._post("/v1/pairing/revoke", json={"client_id": client_id})
        return dto.RevokeResponse.model_validate(response.json())

    async def pair(self, code: str) -> ClientCredentials:
        """Exchange ``code`` and persist the resulting credentials (if a store)."""
        exchanged = await self.exchange(code)
        credentials = ClientCredentials(
            token=exchanged.token, client_id=exchanged.client_id
        )
        if self._store is not None:
            self._store.save(credentials)
        return credentials

    async def _post(
        self, path: str, *, json: Mapping[str, Any] | None = None
    ) -> httpx.Response:
        try:
            response = await self._client.post(path, json=json)
        except httpx.HTTPError as exc:  # pragma: no cover - transport failure
            raise GatewayTransportError(str(exc)) from exc
        _raise_for(response)
        return response


__all__ = ["PairingClient"]
