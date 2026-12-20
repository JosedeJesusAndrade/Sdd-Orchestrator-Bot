"""Tests for APK onboarding, client config store and exchange-only pairing.

Covers R-CFG-01..05 and R-FLET-09 (P3): runtime detection, URL validation,
tolerant/atomic config persistence, bootstrap URL precedence, exchange-only
pairing (never ``/v1/pairing/code`` in the APK), preseed handling, actionable
errors and the onboarding/Settings views. Hermetic: tmp_path + MockTransport.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import cast

import flet as ft
import httpx
import pytest

from flet_app.main import prepare_client
from flet_app.onboarding import (
    API_BASE_URL_ENV,
    DEFAULT_WORKSHOP_BASE_URL,
    OnboardingError,
    OnboardingRequiredError,
    OnboardingUrlError,
    complete_onboarding,
    exchange_pairing_code,
    onboarding_error_message,
    resolve_bootstrap,
    validate_base_url,
)
from flet_app.runtime import FletAppRuntime, detect_runtime
from flet_app.screens.onboarding_screen import build_onboarding_screen
from flet_app.screens.settings_screen import (
    build_settings_screen,
    mask_client_id,
    pairing_status_text,
)
from gateway.auth import ClientCredentials, LocalTokenStore, resolve_token_path
from gateway.client_config import (
    DEFAULT_CONFIG_PATH,
    ClientConfig,
    LocalConfigStore,
    resolve_config_path,
)
from gateway.errors import (
    GatewayAuthError,
    GatewayNotFoundError,
    GatewayTransportError,
    GatewayValidationError,
)

_APK_URL = "https://api.example.com"


class FakePage:
    """Minimal ``ft.Page`` stand-in for the pure screen tests."""

    def __init__(self) -> None:
        self.update_calls = 0

    def update(self, *controls: object) -> None:
        self.update_calls += 1


def _client(transport: httpx.MockTransport, base_url: str = _APK_URL) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=transport, base_url=base_url)


def _exchange_transport(
    seen: list[tuple[str, str]],
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.url.path == "/v1/pairing/code":
            raise AssertionError("APK onboarding must never call /v1/pairing/code")
        if request.url.path == "/v1/pairing/exchange":
            return httpx.Response(200, json={"token": "tok-1", "client_id": "cli-1"})
        if request.url.path == "/v1/identity/migrate":
            return httpx.Response(
                200,
                json={"migrated": False, "outcome": "noop_no_source", "sessions": 0},
            )
        raise AssertionError(f"unexpected path {request.url.path}")

    return httpx.MockTransport(handler)


def _status_transport(status: int) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/pairing/exchange":
            return httpx.Response(
                status,
                json={"detail": "nope", "error": {"code": "bad", "kind": "auth"}},
            )
        raise AssertionError(f"unexpected path {request.url.path}")

    return httpx.MockTransport(handler)


# ── 3.2 runtime detection ──────────────────────────────────────────────


def test_detect_runtime_explicit_override_and_storage_fallback() -> None:
    assert detect_runtime({"FLET_APP_RUNTIME": "apk"}) is FletAppRuntime.APK
    assert detect_runtime({"FLET_APP_RUNTIME": " WORKSHOP "}) is FletAppRuntime.WORKSHOP
    assert (
        detect_runtime(
            {"FLET_APP_RUNTIME": "workshop", "FLET_APP_STORAGE_DATA": "/tmp/data"}
        )
        is FletAppRuntime.WORKSHOP
    )
    assert (
        detect_runtime({"FLET_APP_RUNTIME": "apk", "FLET_APP_STORAGE_DATA": ""})
        is FletAppRuntime.APK
    )


def test_detect_runtime_fails_closed_to_apk_with_storage() -> None:
    assert detect_runtime({}) is FletAppRuntime.WORKSHOP
    assert detect_runtime({"FLET_APP_STORAGE_DATA": ""}) is FletAppRuntime.WORKSHOP
    assert detect_runtime({"FLET_APP_STORAGE_DATA": "   "}) is FletAppRuntime.WORKSHOP
    assert (
        detect_runtime({"FLET_APP_STORAGE_DATA": "/data/user/0/app/files"})
        is FletAppRuntime.APK
    )
    # Invalid/blank explicit values are tolerated and fall back to storage/env.
    assert (
        detect_runtime({"FLET_APP_RUNTIME": "bogus", "FLET_APP_STORAGE_DATA": "/x"})
        is FletAppRuntime.APK
    )
    assert detect_runtime({"FLET_APP_RUNTIME": "bogus"}) is FletAppRuntime.WORKSHOP


# ── 3.3 URL validation ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "error"),
    [
        ("", "url_empty"),
        ("   ", "url_empty"),
        ("ftp://example.com", "url_scheme"),
        ("https://user:pass@example.com", "url_credentials"),
        ("https://@example.com", "url_credentials"),
        ("https://", "url_host"),
        ("https://example.com:notaport", "url_host"),
        ("http://192.168.1.10:8000", "url_https_required"),
        ("http://localhost:8000", "url_https_required"),
    ],
)
def test_validate_base_url_apk_rejects_invalid_or_insecure(
    raw: str, error: str
) -> None:
    result = validate_base_url(raw, runtime=FletAppRuntime.APK)

    assert result.ok is False
    assert result.value is None
    assert result.error == error


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "127.1.2.3", "::1", "0.0.0.0"])
def test_validate_base_url_apk_rejects_loopback_even_over_https(host: str) -> None:
    formatted = f"[{host}]" if ":" in host else host
    result = validate_base_url(
        f"https://{formatted}:8443", runtime=FletAppRuntime.APK
    )

    assert result.ok is False
    assert result.error == "url_loopback"


def test_validate_base_url_apk_accepts_https_public_and_normalizes() -> None:
    result = validate_base_url("  https://api.example.com/  ", runtime=FletAppRuntime.APK)

    assert result.ok is True
    assert result.value == "https://api.example.com"
    assert result.error is None


def test_validate_base_url_workshop_allows_http_lan_and_loopback() -> None:
    lan = validate_base_url(
        "http://192.168.1.10:8000", runtime=FletAppRuntime.WORKSHOP
    )
    loopback = validate_base_url(
        "http://127.0.0.1:8000/", runtime=FletAppRuntime.WORKSHOP
    )

    assert lan.ok is True and lan.value == "http://192.168.1.10:8000"
    assert loopback.ok is True and loopback.value == "http://127.0.0.1:8000"
    assert (
        validate_base_url("http://user@host", runtime=FletAppRuntime.WORKSHOP).error
        == "url_credentials"
    )


def test_validation_and_exchange_errors_have_actionable_copy() -> None:
    assert "HTTPS" in onboarding_error_message(OnboardingUrlError("url_https_required"))
    assert "localhost" in onboarding_error_message(OnboardingUrlError("url_loopback"))
    assert "usuario" in onboarding_error_message(OnboardingUrlError("url_credentials"))
    assert "código" in onboarding_error_message(OnboardingError("x", code="code_required"))
    assert "401" in onboarding_error_message(
        GatewayAuthError("unauthorized", status=401)
    )
    assert "404" in onboarding_error_message(
        GatewayNotFoundError("not found", status=404)
    )
    assert "400" in onboarding_error_message(
        GatewayValidationError("invalid", status=400)
    )
    assert "conectar" in onboarding_error_message(GatewayTransportError("no route"))


# ── 3.1 config store + storage paths ───────────────────────────────────


def test_config_path_resolution_uses_storage_then_dev_fallback(tmp_path: Path) -> None:
    env = {"FLET_APP_STORAGE_DATA": str(tmp_path)}
    assert resolve_config_path(env) == tmp_path / "flet_client_config.json"
    assert resolve_token_path(env) == tmp_path / "flet_client.json"
    assert resolve_config_path({}) == DEFAULT_CONFIG_PATH == (
        Path("data") / "flet_client_config.json"
    )
    assert resolve_config_path({"FLET_APP_STORAGE_DATA": "  "}) == DEFAULT_CONFIG_PATH


def test_config_store_save_is_atomic_and_load_is_tolerant(tmp_path: Path) -> None:
    path = tmp_path / "storage" / "flet_client_config.json"
    store = LocalConfigStore(path)

    assert store.load() == ClientConfig()
    store.save(ClientConfig(api_base_url=_APK_URL))
    assert store.load() == ClientConfig(api_base_url=_APK_URL)
    assert path.is_file()
    assert not path.with_name(f"{path.name}.tmp").exists()

    store.save(ClientConfig(api_base_url="https://other.example.com"))
    assert store.load().api_base_url == "https://other.example.com"

    store.clear()
    assert not path.exists()
    store.clear()

    path.parent.mkdir(parents=True, exist_ok=True)
    for raw in ("{not-json", "[]", '{"api_base_url": 3}', '{"api_base_url": "   "}'):
        path.write_text(raw, encoding="utf-8")
        assert store.load() == ClientConfig()


# ── 3.3 bootstrap precedence ───────────────────────────────────────────


def test_resolve_bootstrap_url_precedence_explicit_env_stored(tmp_path: Path) -> None:
    config_store = LocalConfigStore(tmp_path / "flet_client_config.json")
    token_store = LocalTokenStore(tmp_path / "flet_client.json")
    config_store.save(ClientConfig(api_base_url="https://stored.example.com"))

    stored = resolve_bootstrap(
        runtime=FletAppRuntime.APK,
        env={},
        config_store=config_store,
        token_store=token_store,
    )
    env_plan = resolve_bootstrap(
        runtime=FletAppRuntime.APK,
        env={API_BASE_URL_ENV: "https://env.example.com"},
        config_store=config_store,
        token_store=token_store,
    )
    explicit_plan = resolve_bootstrap(
        runtime=FletAppRuntime.APK,
        env={API_BASE_URL_ENV: "https://env.example.com"},
        config_store=config_store,
        token_store=token_store,
        explicit_base_url="https://explicit.example.com/",
    )

    assert stored.base_url == "https://stored.example.com"
    assert env_plan.base_url == "https://env.example.com"
    assert explicit_plan.base_url == "https://explicit.example.com"
    assert explicit_plan.needs_url is False
    assert explicit_plan.needs_pairing is True


def test_resolve_bootstrap_apk_has_no_loopback_default_and_invalid_falls_back_to_onboarding(
    tmp_path: Path,
) -> None:
    config_store = LocalConfigStore(tmp_path / "flet_client_config.json")
    token_store = LocalTokenStore(tmp_path / "flet_client.json")

    empty = resolve_bootstrap(
        runtime=FletAppRuntime.APK,
        env={},
        config_store=config_store,
        token_store=token_store,
    )
    invalid = resolve_bootstrap(
        runtime=FletAppRuntime.APK,
        env={API_BASE_URL_ENV: "https://env.example.com"},
        config_store=config_store,
        token_store=token_store,
        explicit_base_url="http://192.168.1.10:8000",
    )

    assert empty.base_url is None
    assert empty.needs_url is True and empty.needs_pairing is True
    # Explicit invalid URL must not silently fall through to the env/default.
    assert invalid.base_url is None
    assert invalid.needs_url is True


def test_resolve_bootstrap_workshop_defaults_to_loopback(tmp_path: Path) -> None:
    config_store = LocalConfigStore(tmp_path / "flet_client_config.json")
    token_store = LocalTokenStore(tmp_path / "flet_client.json")

    plan = resolve_bootstrap(
        runtime=FletAppRuntime.WORKSHOP,
        env={},
        config_store=config_store,
        token_store=token_store,
    )

    assert plan.base_url == DEFAULT_WORKSHOP_BASE_URL
    assert plan.needs_url is False
    assert plan.needs_pairing is True


def test_resolve_bootstrap_preseed_token_without_url_needs_url_only(
    tmp_path: Path,
) -> None:
    config_store = LocalConfigStore(tmp_path / "flet_client_config.json")
    token_store = LocalTokenStore(tmp_path / "flet_client.json")
    token_store.save(ClientCredentials(token="pre", client_id="pre-client"))

    plan = resolve_bootstrap(
        runtime=FletAppRuntime.APK,
        env={},
        config_store=config_store,
        token_store=token_store,
    )

    assert plan.base_url is None
    assert plan.needs_url is True
    assert plan.needs_pairing is False
    assert plan.credentials is not None
    assert plan.credentials.token == "pre"


# ── 3.3/3.5 exchange-only onboarding + prepare_client ──────────────────


async def test_complete_onboarding_apk_exchanges_code_and_persists(
    tmp_path: Path,
) -> None:
    seen: list[tuple[str, str]] = []
    config_store = LocalConfigStore(tmp_path / "flet_client_config.json")
    token_store = LocalTokenStore(tmp_path / "flet_client.json")
    http = _client(_exchange_transport(seen))

    result = await complete_onboarding(
        raw_url=_APK_URL + "/",
        code="abc123",
        runtime=FletAppRuntime.APK,
        http=http,
        config_store=config_store,
        token_store=token_store,
    )
    await http.aclose()

    assert result.base_url == _APK_URL
    assert result.credentials.token == "tok-1"
    assert result.paired is True
    assert seen == [("POST", "/v1/pairing/exchange")]
    assert token_store.load() == ClientCredentials(token="tok-1", client_id="cli-1")
    assert config_store.load().api_base_url == _APK_URL


async def test_complete_onboarding_preseed_token_is_url_only(tmp_path: Path) -> None:
    config_store = LocalConfigStore(tmp_path / "flet_client_config.json")
    token_store = LocalTokenStore(tmp_path / "flet_client.json")
    token_store.save(ClientCredentials(token="pre", client_id="pre-client"))

    result = await complete_onboarding(
        raw_url=_APK_URL,
        code=None,
        runtime=FletAppRuntime.APK,
        config_store=config_store,
        token_store=token_store,
    )

    assert result.paired is False
    assert result.credentials.token == "pre"
    assert config_store.load().api_base_url == _APK_URL


async def test_complete_onboarding_rejects_invalid_url_and_missing_code(
    tmp_path: Path,
) -> None:
    config_store = LocalConfigStore(tmp_path / "flet_client_config.json")
    token_store = LocalTokenStore(tmp_path / "flet_client.json")

    with pytest.raises(OnboardingUrlError) as url_exc:
        await complete_onboarding(
            raw_url="http://192.168.1.10:8000",
            code="abc",
            runtime=FletAppRuntime.APK,
            config_store=config_store,
            token_store=token_store,
        )
    assert url_exc.value.error == "url_https_required"

    with pytest.raises(OnboardingError) as code_exc:
        await complete_onboarding(
            raw_url=_APK_URL,
            code="  ",
            runtime=FletAppRuntime.APK,
            config_store=config_store,
            token_store=token_store,
        )
    assert code_exc.value.code == "code_required"


@pytest.mark.parametrize(
    ("status", "error_type"),
    [
        (400, GatewayValidationError),
        (401, GatewayAuthError),
        (404, GatewayNotFoundError),
    ],
)
async def test_complete_onboarding_maps_exchange_http_errors(
    tmp_path: Path, status: int, error_type: type[Exception]
) -> None:
    config_store = LocalConfigStore(tmp_path / "flet_client_config.json")
    token_store = LocalTokenStore(tmp_path / "flet_client.json")
    http = _client(_status_transport(status))

    with pytest.raises(error_type):
        await complete_onboarding(
            raw_url=_APK_URL,
            code="bad",
            runtime=FletAppRuntime.APK,
            http=http,
            config_store=config_store,
            token_store=token_store,
        )
    await http.aclose()
    assert token_store.load() is None
    assert config_store.load() == ClientConfig()


async def test_complete_onboarding_maps_transport_failure(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no api", request=request)

    config_store = LocalConfigStore(tmp_path / "flet_client_config.json")
    token_store = LocalTokenStore(tmp_path / "flet_client.json")
    http = _client(httpx.MockTransport(handler))

    with pytest.raises(GatewayTransportError):
        await complete_onboarding(
            raw_url=_APK_URL,
            code="abc",
            runtime=FletAppRuntime.APK,
            http=http,
            config_store=config_store,
            token_store=token_store,
        )
    await http.aclose()


async def test_exchange_pairing_code_always_exchanges_and_replaces_token(
    tmp_path: Path,
) -> None:
    seen: list[tuple[str, str]] = []
    config_store = LocalConfigStore(tmp_path / "flet_client_config.json")
    token_store = LocalTokenStore(tmp_path / "flet_client.json")
    token_store.save(ClientCredentials(token="old", client_id="old-client"))
    http = _client(_exchange_transport(seen))

    result = await exchange_pairing_code(
        raw_url=_APK_URL,
        code="new-code",
        runtime=FletAppRuntime.APK,
        http=http,
        config_store=config_store,
        token_store=token_store,
    )
    await http.aclose()

    assert result.paired is True
    assert result.credentials.token == "tok-1"
    assert token_store.load() == ClientCredentials(token="tok-1", client_id="cli-1")
    assert seen == [("POST", "/v1/pairing/exchange")]


async def test_prepare_client_apk_exchanges_only_and_persists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLET_APP_STORAGE_DATA", str(tmp_path))
    monkeypatch.delenv("FLET_APP_RUNTIME", raising=False)
    monkeypatch.delenv(API_BASE_URL_ENV, raising=False)
    seen: list[tuple[str, str]] = []
    http = _client(_exchange_transport(seen))

    session = await prepare_client(
        base_url=_APK_URL,
        pairing_code="abc123",
        http=http,
    )
    await session.http.aclose()

    assert session.base_url == _APK_URL
    assert session.credentials.token == "tok-1"
    assert seen == [
        ("POST", "/v1/pairing/exchange"),
        ("POST", "/v1/identity/migrate"),
    ]
    assert (tmp_path / "flet_client.json").is_file()
    assert (tmp_path / "flet_client_config.json").is_file()


async def test_prepare_client_apk_without_credentials_or_code_requires_onboarding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLET_APP_STORAGE_DATA", str(tmp_path))
    monkeypatch.delenv("FLET_APP_RUNTIME", raising=False)
    monkeypatch.delenv(API_BASE_URL_ENV, raising=False)

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"no request expected, got {request.url.path}")

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url=_APK_URL
    )
    with pytest.raises(OnboardingRequiredError) as exc:
        await prepare_client(base_url=_APK_URL, http=http)
    await http.aclose()

    assert exc.value.needs_pairing is True
    assert exc.value.needs_url is False


async def test_prepare_client_apk_preseed_token_missing_url_needs_url_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLET_APP_STORAGE_DATA", str(tmp_path))
    monkeypatch.delenv("FLET_APP_RUNTIME", raising=False)
    monkeypatch.delenv(API_BASE_URL_ENV, raising=False)
    token_store = LocalTokenStore(tmp_path / "flet_client.json")
    token_store.save(ClientCredentials(token="pre", client_id="pre-client"))
    http = _client(_exchange_transport([]))

    with pytest.raises(OnboardingRequiredError) as exc:
        await prepare_client(store=token_store, http=http)
    await http.aclose()

    assert exc.value.needs_url is True
    assert exc.value.needs_pairing is False


async def test_prepare_client_apk_preseed_token_reuses_without_pairing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLET_APP_STORAGE_DATA", str(tmp_path))
    monkeypatch.delenv("FLET_APP_RUNTIME", raising=False)
    token_store = LocalTokenStore(tmp_path / "flet_client.json")
    token_store.save(ClientCredentials(token="pre", client_id="pre-client"))
    seen: list[tuple[str, str]] = []
    http = _client(_exchange_transport(seen))

    session = await prepare_client(base_url=_APK_URL, http=http)
    await session.http.aclose()

    assert session.credentials.token == "pre"
    assert seen == [("POST", "/v1/identity/migrate")]


async def test_prepare_client_apk_rejects_cleartext_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLET_APP_STORAGE_DATA", str(tmp_path))
    monkeypatch.delenv("FLET_APP_RUNTIME", raising=False)
    http = _client(_exchange_transport([]), base_url="http://192.168.1.10:8000")

    with pytest.raises(OnboardingRequiredError) as exc:
        await prepare_client(
            base_url="http://192.168.1.10:8000",
            pairing_code="abc",
            http=http,
        )
    await http.aclose()
    assert exc.value.needs_url is True


async def test_prepare_client_propagates_revoked_token_401(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLET_APP_STORAGE_DATA", str(tmp_path))
    monkeypatch.delenv("FLET_APP_RUNTIME", raising=False)
    token_store = LocalTokenStore(tmp_path / "flet_client.json")
    token_store.save(ClientCredentials(token="revoked", client_id="revoked-client"))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/identity/migrate":
            return httpx.Response(401, json={"detail": "revoked"})
        raise AssertionError(f"unexpected path {request.url.path}")

    http = _client(httpx.MockTransport(handler))

    with pytest.raises(GatewayAuthError):
        await prepare_client(base_url=_APK_URL, http=http)
    await http.aclose()


async def test_prepare_client_workshop_uses_api_base_url_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("FLET_APP_STORAGE_DATA", raising=False)
    monkeypatch.delenv("FLET_APP_RUNTIME", raising=False)
    monkeypatch.setenv(API_BASE_URL_ENV, "http://192.168.1.50:9000")
    token_store = LocalTokenStore(tmp_path / "flet_client.json")
    token_store.save(ClientCredentials(token="pre", client_id="pre-client"))
    seen: list[tuple[str, str]] = []
    http = _client(_exchange_transport(seen), base_url="http://192.168.1.50:9000")

    session = await prepare_client(
        store=token_store, http=http, runtime=FletAppRuntime.WORKSHOP
    )
    await session.http.aclose()

    assert session.base_url == "http://192.168.1.50:9000"
    assert seen == [("POST", "/v1/identity/migrate")]


# ── 3.4 screens ────────────────────────────────────────────────────────


def test_onboarding_screen_validates_url_and_calls_submit() -> None:
    page = FakePage()
    calls: list[tuple[str, str | None]] = []
    screen = build_onboarding_screen(
        cast(ft.Page, page),
        runtime=FletAppRuntime.APK,
        needs_pairing=True,
        on_submit=lambda url, code: calls.append((url, code)),
    )
    screen.url_field.value = "http://192.168.1.10:8000"
    screen.code_field.value = "abc123"

    cast(Callable[[object], None], screen.submit_button.on_click)(None)
    assert calls == []
    assert screen.error_text.visible is True
    assert "HTTPS" in (screen.error_text.value or "")

    screen.url_field.value = _APK_URL + "/"
    cast(Callable[[object], None], screen.submit_button.on_click)(None)
    assert calls == [(_APK_URL, "abc123")]
    assert screen.error_text.visible is False


def test_onboarding_screen_requires_code_only_when_pairing() -> None:
    page = FakePage()
    calls: list[tuple[str, str | None]] = []
    screen = build_onboarding_screen(
        cast(ft.Page, page),
        runtime=FletAppRuntime.APK,
        needs_pairing=True,
        on_submit=lambda url, code: calls.append((url, code)),
    )
    screen.url_field.value = _APK_URL
    cast(Callable[[object], None], screen.submit_button.on_click)(None)
    assert calls == []
    assert "código" in (screen.error_text.value or "")

    preseed = build_onboarding_screen(
        cast(ft.Page, page),
        runtime=FletAppRuntime.APK,
        needs_pairing=False,
        on_submit=lambda url, code: calls.append((url, code)),
    )
    assert preseed.code_field.visible is False
    preseed.url_field.value = _APK_URL
    cast(Callable[[object], None], preseed.submit_button.on_click)(None)
    assert calls == [(_APK_URL, None)]


def test_onboarding_screen_loading_and_error_state() -> None:
    page = FakePage()
    screen = build_onboarding_screen(
        cast(ft.Page, page),
        runtime=FletAppRuntime.APK,
        on_submit=lambda _url, _code: None,
    )

    screen.set_loading(True)
    assert screen.progress.visible is True
    assert screen.submit_button.disabled is True
    screen.set_error("falló")
    assert screen.progress.visible is False
    assert screen.submit_button.disabled is False
    assert screen.error_text.visible is True
    screen.set_error(None)
    assert screen.error_text.visible is False


def test_settings_screen_edit_url_repair_disconnect_and_back() -> None:
    page = FakePage()
    saved: list[str] = []
    repaired: list[tuple[str, str]] = []
    disconnected: list[bool] = []
    backed: list[bool] = []
    screen = build_settings_screen(
        cast(ft.Page, page),
        runtime=FletAppRuntime.APK,
        current_url=_APK_URL,
        client_id="client-123456",
        on_save_url=lambda url: saved.append(url),
        on_repair=lambda url, code: repaired.append((url, code)),
        on_disconnect=lambda: disconnected.append(True),
        on_back=lambda: backed.append(True),
    )

    assert screen.url_text.value == _APK_URL
    assert screen.status_text.value is not None
    assert "Emparejado" in (screen.status_text.value or "")

    screen.url_field.value = "http://bad.example.com"
    cast(Callable[[object], None], screen.save_url_button.on_click)(None)
    assert saved == []
    assert screen.error_text.visible is True

    screen.url_field.value = "https://new.example.com/"
    cast(Callable[[object], None], screen.save_url_button.on_click)(None)
    assert saved == ["https://new.example.com"]

    cast(Callable[[object], None], screen.repair_button.on_click)(None)
    assert repaired == []
    assert "código" in (screen.error_text.value or "")
    screen.code_field.value = "code-9"
    cast(Callable[[object], None], screen.repair_button.on_click)(None)
    assert repaired == [("https://new.example.com", "code-9")]

    cast(Callable[[object], None], screen.disconnect_button.on_click)(None)
    cast(Callable[[object], None], screen.back_button.on_click)(None)
    assert disconnected == [True]
    assert backed == [True]


def test_settings_screen_masks_client_id_and_handles_missing() -> None:
    assert mask_client_id(None) == "Sin emparejar"
    assert mask_client_id("abcd") == "••••"
    masked = mask_client_id("client-123456")
    assert "123456" not in masked
    assert masked.startswith("cl") and masked.endswith("56")
    assert pairing_status_text(None) == "Sin emparejar"
    assert "Emparejado" in pairing_status_text("client-123456")
