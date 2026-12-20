"""Client onboarding: URL validation, bootstrap resolution and exchange pairing.

This is the flet-free decision layer for the first-run/Settings flow
(R-CFG-01..05, R-FLET-09):

* :func:`validate_base_url` validates ``http``/``https`` URLs and, in the APK
  runtime, requires HTTPS and rejects loopback/unspecified hosts;
* :func:`resolve_bootstrap` resolves the URL precedence (explicit argument >
  ``API_BASE_URL`` env > stored config > loopback default only for the
  workshop) and reports whether the URL/token still need onboarding;
* :func:`complete_onboarding` persists a preseeded token (URL-only) or
  exchanges a pairing code via ``POST /v1/pairing/exchange`` — it NEVER calls
  ``POST /v1/pairing/code``;
* :func:`exchange_pairing_code` always performs the exchange (Settings
  re-pair) and persists URL + token;
* :func:`onboarding_error_message` maps typed failures to actionable copy.

It imports only stdlib, ``httpx``, ``gateway.auth``/``gateway.errors``/
``gateway.pairing``, ``gateway.client_config`` and ``flet_app.runtime`` — no
``flet``, no ``api`` and no server stack.
"""

from __future__ import annotations

import ipaddress
import os
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from flet_app.runtime import FletAppRuntime
from gateway.auth import ClientCredentials, LocalTokenStore, resolve_token_path
from gateway.client_config import ClientConfig, LocalConfigStore, resolve_config_path
from gateway.errors import (
    GatewayAuthError,
    GatewayError,
    GatewayNotFoundError,
    GatewayTransportError,
    GatewayValidationError,
)
from gateway.pairing import PairingClient

#: Loopback default kept for the dev-only workshop (APK has no default URL).
DEFAULT_WORKSHOP_BASE_URL = "http://127.0.0.1:8000"

#: Env var holding the API base URL (explicit arg wins over this).
API_BASE_URL_ENV = "API_BASE_URL"

#: Request timeout used by onboarding-owned HTTP clients.
ONBOARDING_HTTP_TIMEOUT = httpx.Timeout(30.0)

_URL_ERROR_MESSAGES: dict[str, str] = {
    "url_empty": "Ingresa la URL de la API.",
    "url_scheme": "La URL debe comenzar con https:// (o http:// solo en el taller).",
    "url_host": "La URL no tiene un host válido.",
    "url_credentials": "La URL no debe incluir usuario ni contraseña.",
    "url_https_required": (
        "En la app la conexión debe ser HTTPS (TLS). Usa la dirección HTTPS del "
        "servidor o un túnel seguro; http:// solo se permite en el taller."
    ),
    "url_loopback": (
        "La URL no puede apuntar a localhost, 127.0.0.1 ni 0.0.0.0 en la app. "
        "Usa la dirección HTTPS accesible desde el dispositivo."
    ),
}


class OnboardingError(Exception):
    """Base typed onboarding failure with a machine-readable ``code``."""

    def __init__(self, detail: str = "", *, code: str = "onboarding_error") -> None:
        self.detail = detail
        self.code = code
        super().__init__(detail or code)


class OnboardingRequiredError(OnboardingError):
    """The client cannot start until the user completes onboarding."""

    def __init__(
        self,
        detail: str = "onboarding required",
        *,
        needs_url: bool = False,
        needs_pairing: bool = False,
    ) -> None:
        self.needs_url = needs_url
        self.needs_pairing = needs_pairing
        super().__init__(detail, code="onboarding_required")


class OnboardingUrlError(OnboardingError):
    """The supplied API base URL is invalid (``error`` is the validation code)."""

    def __init__(self, error: str) -> None:
        self.error = error
        super().__init__(error, code=error)


@dataclass(frozen=True, slots=True)
class UrlValidation:
    """Result of validating a candidate API base URL."""

    ok: bool
    value: str | None
    error: str | None


@dataclass(frozen=True, slots=True)
class BootstrapPlan:
    """What the startup flow needs before building the client/gateway."""

    base_url: str | None
    credentials: ClientCredentials | None
    needs_url: bool
    needs_pairing: bool


@dataclass(frozen=True, slots=True)
class OnboardingResult:
    """Outcome of a successful onboarding/url-save/re-pair operation."""

    base_url: str
    credentials: ClientCredentials
    paired: bool


def _is_loopback_host(host: str) -> bool:
    """Return True for localhost names, loopback IPs and the unspecified IP."""
    candidate = host.strip().lower().rstrip(".")
    if candidate == "localhost" or candidate.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(candidate)
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


def validate_base_url(raw: str, *, runtime: FletAppRuntime) -> UrlValidation:
    """Validate ``raw`` as an API base URL for ``runtime``."""
    text = (raw or "").strip()
    if not text:
        return UrlValidation(ok=False, value=None, error="url_empty")
    try:
        parsed = urlsplit(text)
    except ValueError:
        return UrlValidation(ok=False, value=None, error="url_scheme")
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return UrlValidation(ok=False, value=None, error="url_scheme")
    if "@" in parsed.netloc or parsed.username is not None or parsed.password is not None:
        return UrlValidation(ok=False, value=None, error="url_credentials")
    try:
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError:
        return UrlValidation(ok=False, value=None, error="url_host")
    if not hostname:
        return UrlValidation(ok=False, value=None, error="url_host")
    if runtime is FletAppRuntime.APK:
        if scheme != "https":
            return UrlValidation(ok=False, value=None, error="url_https_required")
        if _is_loopback_host(hostname):
            return UrlValidation(ok=False, value=None, error="url_loopback")
    return UrlValidation(ok=True, value=text.rstrip("/"), error=None)


def resolve_bootstrap(
    *,
    runtime: FletAppRuntime,
    env: Mapping[str, str] | None = None,
    config_store: LocalConfigStore | None = None,
    token_store: LocalTokenStore | None = None,
    explicit_base_url: str | None = None,
) -> BootstrapPlan:
    """Resolve URL precedence and the remaining onboarding state."""
    env_map = os.environ if env is None else env
    resolved_config_store = (
        config_store if config_store is not None else LocalConfigStore(resolve_config_path(env_map))
    )
    resolved_token_store = (
        token_store if token_store is not None else LocalTokenStore(resolve_token_path(env_map))
    )
    credentials = resolved_token_store.load()
    candidate: str | None = None
    explicit = (explicit_base_url or "").strip()
    if explicit:
        candidate = explicit
    else:
        env_url = (env_map.get(API_BASE_URL_ENV) or "").strip()
        if env_url:
            candidate = env_url
        else:
            stored = (resolved_config_store.load().api_base_url or "").strip()
            if stored:
                candidate = stored
            elif runtime is FletAppRuntime.WORKSHOP:
                candidate = DEFAULT_WORKSHOP_BASE_URL
    base_url: str | None = None
    if candidate is not None:
        validation = validate_base_url(candidate, runtime=runtime)
        if validation.ok:
            base_url = validation.value
    return BootstrapPlan(
        base_url=base_url,
        credentials=credentials,
        needs_url=base_url is None,
        needs_pairing=credentials is None,
    )


async def exchange_pairing_code(
    *,
    raw_url: str,
    code: str | None,
    runtime: FletAppRuntime,
    http: httpx.AsyncClient | None = None,
    config_store: LocalConfigStore | None = None,
    token_store: LocalTokenStore | None = None,
) -> OnboardingResult:
    """Exchange ``code`` at ``/v1/pairing/exchange`` and persist URL + token.

    Never calls ``/v1/pairing/code``. Used by Settings re-pair (always
    exchanges, even when a token is already stored) and by
    :func:`complete_onboarding` when no token is present.
    """
    validation = validate_base_url(raw_url, runtime=runtime)
    if not validation.ok or validation.value is None:
        raise OnboardingUrlError(validation.error or "url_scheme")
    normalized = validation.value
    clean_code = (code or "").strip()
    if not clean_code:
        raise OnboardingError("pairing code required", code="code_required")
    resolved_config_store = (
        config_store if config_store is not None else LocalConfigStore(resolve_config_path())
    )
    resolved_token_store = (
        token_store if token_store is not None else LocalTokenStore(resolve_token_path())
    )
    client = (
        http
        if http is not None
        else httpx.AsyncClient(base_url=normalized, timeout=ONBOARDING_HTTP_TIMEOUT)
    )
    try:
        pairing = PairingClient(client, store=resolved_token_store)
        credentials = await pairing.pair(clean_code)
        resolved_config_store.save(ClientConfig(api_base_url=normalized))
    finally:
        if http is None:
            await client.aclose()
    return OnboardingResult(
        base_url=normalized,
        credentials=credentials,
        paired=True,
    )


async def complete_onboarding(
    *,
    raw_url: str,
    code: str | None,
    runtime: FletAppRuntime,
    http: httpx.AsyncClient | None = None,
    config_store: LocalConfigStore | None = None,
    token_store: LocalTokenStore | None = None,
) -> OnboardingResult:
    """Persist a preseeded token (URL-only) or exchange a code for a token."""
    validation = validate_base_url(raw_url, runtime=runtime)
    if not validation.ok or validation.value is None:
        raise OnboardingUrlError(validation.error or "url_scheme")
    normalized = validation.value
    resolved_config_store = (
        config_store if config_store is not None else LocalConfigStore(resolve_config_path())
    )
    resolved_token_store = (
        token_store if token_store is not None else LocalTokenStore(resolve_token_path())
    )
    credentials = resolved_token_store.load()
    if credentials is not None:
        resolved_config_store.save(ClientConfig(api_base_url=normalized))
        return OnboardingResult(
            base_url=normalized,
            credentials=credentials,
            paired=False,
        )
    return await exchange_pairing_code(
        raw_url=normalized,
        code=code,
        runtime=runtime,
        http=http,
        config_store=resolved_config_store,
        token_store=resolved_token_store,
    )


def onboarding_error_message(exc: BaseException) -> str:
    """Return actionable neutral-Spanish copy for an onboarding failure."""
    if isinstance(exc, OnboardingUrlError):
        return _URL_ERROR_MESSAGES.get(
            exc.error, "La URL de la API no es válida. Revisa el formato e intenta de nuevo."
        )
    if isinstance(exc, OnboardingError):
        if exc.code == "code_required":
            return "Ingresa el código de emparejamiento para conectar la app."
        return f"No se pudo completar la configuración: {exc.detail or exc.code}"
    if isinstance(exc, GatewayAuthError):
        return (
            "El código o el token no es válido o fue revocado (401). Genera un "
            "código nuevo en el servidor y vuelve a emparejar."
        )
    if isinstance(exc, GatewayNotFoundError):
        return (
            "El código de emparejamiento no existe o expiró (404). Genera un "
            "código nuevo y reintenta."
        )
    if isinstance(exc, GatewayValidationError):
        return (
            "El código de emparejamiento es inválido o expiró (400/422). Genera "
            "un código nuevo y reintenta."
        )
    if isinstance(exc, GatewayTransportError):
        return (
            "No se pudo conectar con la API. Revisa la URL, la conexión de red y "
            "el certificado TLS, y vuelve a intentar."
        )
    if isinstance(exc, GatewayError):
        return (
            f"La API rechazó la solicitud ({exc.code}). Revisa la URL y el estado "
            "del servidor e intenta de nuevo."
        )
    return "No se pudo completar la configuración. Revisa la URL e intenta de nuevo."


__all__ = [
    "API_BASE_URL_ENV",
    "DEFAULT_WORKSHOP_BASE_URL",
    "ONBOARDING_HTTP_TIMEOUT",
    "BootstrapPlan",
    "OnboardingError",
    "OnboardingRequiredError",
    "OnboardingResult",
    "OnboardingUrlError",
    "UrlValidation",
    "complete_onboarding",
    "exchange_pairing_code",
    "onboarding_error_message",
    "resolve_bootstrap",
    "validate_base_url",
]
