"""Characterization: OpenCode v2 model catalog (select_models + sources).

Unit coverage of the pure v2 provider/model normalization seam, the split
``/api/provider`` + ``/api/model?types=chat`` HTTP source, strict filter/order/
dedupe/canonical/labels/grouping/default/aliases, TTL/single-flight and the
HTTP -> CLI (plain ``opencode models``) -> aliases -> empty fallback chain.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
from typing import Any

import httpx
import pytest

from services.conversation import ConversationKey
from services.model_catalog import (
    AliasModelsSource,
    CliModelsSource,
    HttpProvidersSource,
    ModelOption,
    OpenCodeModelCatalog,
)
from services.opencode_server.client import OpenCodeServerClient
from services.opencode_v2.models import NormalizedModel, select_models
from tests.characterization_fixtures import (
    V2_CATALOG_PAYLOAD,
    V2_MODELS_PAYLOAD,
    V2_PROVIDERS_PAYLOAD,
    v2_model,
    v2_provider,
)
from tests.conversation_keys import conv


class _Store:
    def __init__(self, model: str) -> None:
        self.model = model
        self.set_calls: list[tuple[ConversationKey, str]] = []

    async def get_model(self, conversation_id: ConversationKey) -> str:
        return self.model

    async def set_model(self, conversation_id: ConversationKey, model: str) -> None:
        self.set_calls.append((conversation_id, model))


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _client(handler: Any) -> OpenCodeServerClient:
    return OpenCodeServerClient(
        "http://127.0.0.1:4096",
        "secret",
        "C:/project/demo",
        transport=httpx.MockTransport(handler),
    )


def _catalog_handler(providers: list[dict[str, Any]], models: list[dict[str, Any]]) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/provider":
            return httpx.Response(
                200, json={"location": {"directory": "C:/project/demo"}, "data": providers}
            )
        if request.url.path == "/api/model":
            assert request.url.params.get("types") == "chat"
            return httpx.Response(
                200, json={"location": {"directory": "C:/project/demo"}, "data": models}
            )
        raise AssertionError(f"unexpected path {request.url.path}")

    return handler


def test_select_models_envelope_filters_and_preserves_server_order() -> None:
    models = select_models(V2_PROVIDERS_PAYLOAD, V2_MODELS_PAYLOAD)

    assert models == [
        NormalizedModel(id="deepseek/deepseek-flash", provider="DeepSeek", label="DeepSeek Flash"),
        NormalizedModel(id="minimax/MiniMax-M3", provider="MiniMax", label="MiniMax-M3"),
    ]


def test_select_models_strict_filter_matrix() -> None:
    providers = {
        "location": {"directory": "x"},
        "data": [
            v2_provider("disabled", activation="disabled"),
            v2_provider("auto", activation="auto"),
            v2_provider("enabled", activation="enabled"),
            v2_provider("missing-activation"),
            {"id": ""},
            "not-a-dict",
        ],
    }
    models = {
        "location": {"directory": "x"},
        "data": [
            v2_model("hidden", "disabled"),
            v2_model("a", "auto"),
            v2_model("a", "enabled"),
            v2_model("a", "missing-activation"),
            v2_model("false", "enabled", enabled=False),
            v2_model("beta", "enabled", status="beta"),
            v2_model("alpha", "enabled", status="alpha"),
            v2_model("deprecated", "enabled", status="deprecated"),
            v2_model("embedding", "enabled", model_type="embedding"),
            v2_model("dict-output", "enabled", output={"text": True}),
            v2_model("no-text", "enabled", output=["image"]),
            {"modelID": "no-caps", "providerID": "enabled", "enabled": True, "status": "active"},
            {
                "modelID": "no-enabled",
                "providerID": "enabled",
                "status": "active",
                "type": "chat",
                "capabilities": {"output": ["text"]},
            },
            {
                "modelID": "str-enabled",
                "providerID": "enabled",
                "enabled": "true",
                "status": "active",
                "type": "chat",
                "capabilities": {"output": ["text"]},
            },
            {
                "modelID": "",
                "providerID": "enabled",
                "enabled": True,
                "status": "active",
                "type": "chat",
                "capabilities": {"output": ["text"]},
            },
            v2_model("unknown-provider", "ghost"),
            v2_model("ok", "enabled"),
            v2_model("ok", "enabled", name="Duplicate"),
            "not-a-dict",
        ],
    }

    selected = select_models(providers, models)

    assert [model.id for model in selected] == [
        "auto/a",
        "enabled/a",
        "missing-activation/a",
        "enabled/ok",
    ]
    assert next(model for model in selected if model.id == "enabled/ok").label == "ok"


def test_select_models_defensive_on_malformed_payloads_and_accepts_bare_lists() -> None:
    assert select_models(None, None) == []
    assert select_models({}, {}) == []
    assert select_models({"data": "bad"}, {"data": "bad"}) == []
    assert select_models({"data": [None, 1, "x"]}, {"data": [None, 1]}) == []
    assert select_models(
        [v2_provider("p", name="Prov")],
        [v2_model("m", "p")],
    ) == [NormalizedModel(id="p/m", provider="Prov", label="m")]


def test_select_models_uses_model_id_and_provider_id_not_alias_fields() -> None:
    providers = [{"id": "p", "activation": "enabled"}]
    models = [
        {
            "id": "alias-id",
            "modelID": "real/model",
            "providerID": "p",
            "canonical": "alias-canonical",
            "enabled": True,
            "status": "active",
            "type": "chat",
            "capabilities": {"output": ["text"]},
        }
    ]

    assert select_models(providers, models) == [
        NormalizedModel(id="p/real/model", provider="p", label="real/model")
    ]


async def test_http_catalog_preserves_served_order_grouping_and_default() -> None:
    providers = [
        v2_provider("minimax", name="MiniMax", activation="auto"),
        v2_provider("deepseek", name="DeepSeek", activation="enabled"),
    ]
    models = [
        v2_model("MiniMax-M3", "minimax"),
        v2_model("deepseek-v4-pro", "deepseek", name="Dev Pro"),
        v2_model("deepseek-flash", "deepseek", name="DeepSeek Flash"),
    ]
    client = _client(_catalog_handler(providers, models))
    try:
        catalog = OpenCodeModelCatalog(
            [HttpProvidersSource(client)],
            _Store("deepseek/deepseek-flash"),
        )
        snapshot = await catalog.list(conv(1))
    finally:
        await client.close()

    assert snapshot.source == "http"
    assert snapshot.degraded is False
    assert [option.id for option in snapshot.options] == [
        "minimax/MiniMax-M3",
        "deepseek/deepseek-v4-pro",
        "deepseek/deepseek-flash",
    ]
    assert [group.provider for group in snapshot.groups] == ["MiniMax", "DeepSeek"]
    assert [option.label for option in snapshot.options] == [
        "MiniMax-M3",
        "Dev Pro",
        "DeepSeek Flash",
    ]
    assert {option.id for option in snapshot.options if option.is_default} == {
        "deepseek/deepseek-flash"
    }


@pytest.mark.parametrize("stored", ["flash", "deepseek-flash"])
async def test_http_catalog_alias_marks_canonical_default_without_persisting(
    stored: str,
) -> None:
    providers = [v2_provider("deepseek", name="DeepSeek")]
    models = [
        v2_model("deepseek-v4-pro", "deepseek", name="Pro"),
        v2_model("deepseek-flash", "deepseek", name="Flash"),
    ]
    client = _client(_catalog_handler(providers, models))
    store = _Store(stored)
    try:
        catalog = OpenCodeModelCatalog([HttpProvidersSource(client)], store)
        snapshot = await catalog.list(conv(1))
    finally:
        await client.close()

    assert {option.id for option in snapshot.options if option.is_default} == {
        "deepseek/deepseek-flash"
    }
    assert store.set_calls == []


async def test_http_catalog_ttl_and_single_flight_with_v2_payload() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/api/provider":
            started.set()
            await release.wait()
            return httpx.Response(200, json=V2_PROVIDERS_PAYLOAD)
        assert request.url.path == "/api/model"
        return httpx.Response(200, json=V2_MODELS_PAYLOAD)

    client = _client(handler)
    clock = _Clock()
    try:
        catalog = OpenCodeModelCatalog(
            [HttpProvidersSource(client)],
            _Store("deepseek/deepseek-flash"),
            ttl=300,
            clock=clock,
        )
        tasks = [asyncio.create_task(catalog.list(conv(index))) for index in range(5)]
        try:
            await asyncio.wait_for(started.wait(), timeout=1.0)
        finally:
            release.set()
        snapshots = await asyncio.wait_for(asyncio.gather(*tasks), timeout=1.0)
        assert len(snapshots) == 5
        assert calls == ["/api/provider", "/api/model"]

        clock.now = 299.0
        await catalog.list(conv(1))
        assert calls == ["/api/provider", "/api/model"]

        clock.now = 300.0
        await asyncio.gather(*(catalog.list(conv(1)) for _ in range(3)))
        assert calls == ["/api/provider", "/api/model", "/api/provider", "/api/model"]
    finally:
        await client.close()


async def test_http_location_error_falls_through_to_cli_plain_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"_tag": "LocationNotFound", "message": "missing"})

    client = _client(failing_handler)
    captured: dict[str, Any] = {}

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured["args"] = args
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout="deepseek/deepseek-flash\nminimax/MiniMax-M3\n",
            stderr="",
        )

    monkeypatch.setattr("services.model_catalog.subprocess.run", fake_run)
    try:
        catalog = OpenCodeModelCatalog(
            [HttpProvidersSource(client), CliModelsSource("opencode"), AliasModelsSource()],
            _Store("deepseek/deepseek-flash"),
        )
        snapshot = await catalog.list(conv(1))
    finally:
        await client.close()

    assert snapshot.source == "cli"
    assert snapshot.degraded is True
    assert [option.id for option in snapshot.options] == [
        "deepseek/deepseek-flash",
        "minimax/MiniMax-M3",
    ]
    assert captured["args"] == ["opencode", "models"]
    assert "--verbose" not in captured["args"]


async def test_cli_models_timeout_falls_through_to_aliases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd=args, timeout=30)

    monkeypatch.setattr("services.model_catalog.subprocess.run", fake_run)
    catalog = OpenCodeModelCatalog(
        [CliModelsSource("opencode"), AliasModelsSource()],
        _Store("deepseek/deepseek-flash"),
    )

    snapshot = await catalog.list(conv(1))

    assert snapshot.source == "aliases"
    assert snapshot.degraded is True
    assert "deepseek/deepseek-flash" in {option.id for option in snapshot.options}


async def test_http_success_stops_later_sources_from_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(
        _catalog_handler(V2_CATALOG_PAYLOAD["providers"], V2_CATALOG_PAYLOAD["models"])
    )
    cli_calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        cli_calls.append(args)
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("services.model_catalog.subprocess.run", fake_run)
    try:
        catalog = OpenCodeModelCatalog(
            [HttpProvidersSource(client), CliModelsSource("opencode")],
            _Store("deepseek/deepseek-flash"),
        )
        snapshot = await catalog.list(conv(1))
    finally:
        await client.close()

    assert snapshot.source == "http"
    assert cli_calls == []
    assert [option.id for option in snapshot.options] == [
        "deepseek/deepseek-flash",
        "minimax/MiniMax-M3",
    ]


def test_logging_exception_does_not_escape_catalog(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class _ExplodingSource:
        name = "http"

        async def fetch(self) -> list[ModelOption]:
            raise RuntimeError("boom")

    async def run() -> Any:
        catalog = OpenCodeModelCatalog([_ExplodingSource()], _Store("deepseek/deepseek-flash"))
        return await catalog.list(conv(1))

    with caplog.at_level(logging.DEBUG):
        snapshot = asyncio.run(run())
    assert snapshot.source == "empty"
    assert snapshot.degraded is True
    assert any(
        getattr(record, "event", "") == "model_catalog_source_failed" for record in caplog.records
    )
