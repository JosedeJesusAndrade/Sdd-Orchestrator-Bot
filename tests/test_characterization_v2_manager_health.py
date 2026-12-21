"""Characterization: v2 manager probe, version guard, config and spawn env.

Covers the authenticated ``GET /api/info`` readiness/version guard, the
no-spawn guard for reachable-but-invalid servers, spawn env ``OPENCODE_PASSWORD``
(preferred/legacy config fallback), password config precedence, diagnostics
without secrets, and the lifecycle unsupported-version log branch.
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

import core_config
import services.opencode_server.manager as manager_module
import services.server_lifecycle as lifecycle
from services.composition import build_prompt_stack
from services.opencode_server.errors import (
    OpenCodeAuthError,
    OpenCodeServerConfigError,
    OpenCodeUnavailableError,
    OpenCodeUnsupportedVersionError,
)
from services.opencode_server.manager import OpenCodeServerManager, ServerConfig
from services.opencode_v2.server_info import ServerProbe


class _FakeStream:
    async def read(self, _size: int = -1) -> bytes:
        return b""


class _FakeProcess:
    def __init__(self, pid: int = 4242) -> None:
        self.pid = pid
        self.returncode: int | None = None
        self.stdout = _FakeStream()
        self.stderr = _FakeStream()

    def terminate(self) -> None:
        self.returncode = 0

    async def wait(self) -> int:
        self.returncode = 0
        return 0


def _response(
    *,
    status: int = 200,
    body: str | None = None,
    json_body: object | None = None,
    content_type: str | None = None,
) -> httpx.Response:
    if json_body is not None:
        return httpx.Response(
            status,
            json=json_body,
            headers={"content-type": content_type or "application/json"},
        )
    return httpx.Response(
        status,
        text="" if body is None else body,
        headers={"content-type": content_type or "application/json"},
    )


def _install_probe(
    monkeypatch: pytest.MonkeyPatch,
    items: list[httpx.Response | Exception],
) -> dict[str, Any]:
    captured: dict[str, Any] = {"urls": [], "kwargs": []}

    class _FakeAsyncClient:
        def __init__(self, **kwargs: Any) -> None:
            captured["kwargs"].append(kwargs)

        async def __aenter__(self) -> _FakeAsyncClient:
            return self

        async def __aexit__(self, *args: Any) -> bool:
            return False

        async def get(self, url: str) -> httpx.Response:
            captured["urls"].append(url)
            item = items.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    return captured


async def test_manager_probe_v2_ok_auth_and_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = OpenCodeServerManager(
        ServerConfig(password="super-secret", host="127.0.0.1", port=4096)
    )
    captured = _install_probe(monkeypatch, [_response(json_body={"version": "2.6.6"})])

    assert await manager.health() is True
    assert manager.last_probe == ServerProbe(ok=True, reason="ok", version="2.6.6")
    assert captured["urls"] == ["http://127.0.0.1:4096/api/info"]
    assert "OPENCODE_SERVER_USERNAME" not in str(captured)
    auth = captured["kwargs"][0]["auth"]
    request = httpx.Request("GET", "http://127.0.0.1:4096/api/info")
    authorized = next(auth.auth_flow(request))
    expected = "Basic " + base64.b64encode(b"opencode:super-secret").decode()
    assert authorized.headers["Authorization"] == expected
    assert manager_module.HEALTH_TIMEOUT == 2.0


async def test_manager_probe_rejects_html_401_old_invalid_500_and_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cases: list[tuple[httpx.Response | Exception, str, str | None]] = [
        (
            _response(status=200, body="<html>OpenCode</html>", content_type="text/html"),
            "html",
            None,
        ),
        (
            _response(status=401, body="unauthorized"),
            "unauthorized",
            None,
        ),
        (
            _response(json_body={"version": "1.19.1"}),
            "unsupported_version",
            "1.19.1",
        ),
        (
            _response(status=200, body="not json"),
            "invalid_json",
            None,
        ),
        (
            _response(json_body={"name": "OpenCode"}),
            "invalid_json",
            None,
        ),
        (
            _response(status=500, body="boom"),
            "http_error",
            None,
        ),
        (
            httpx.ConnectError("refused"),
            "unreachable",
            None,
        ),
    ]
    for response, expected_reason, expected_version in cases:
        manager = OpenCodeServerManager(ServerConfig(password="secret"))
        _install_probe(
            monkeypatch,
            [httpx.Response(200, json={"version": "2.6.6"}), response],
        )
        assert await manager.health() is True
        assert await manager.health() is False
        probe = manager.last_probe
        assert probe is not None
        assert probe.ok is False
        assert probe.reason == expected_reason
        assert probe.version == expected_version
        assert "secret" not in probe.detail

    reset_manager = OpenCodeServerManager(ServerConfig(password="secret"))
    _install_probe(
        monkeypatch,
        [
            _response(status=401),
            _response(json_body={"version": "2.6.6"}),
        ],
    )
    assert await reset_manager.health() is False
    assert await reset_manager.health() is True


async def test_manager_ensure_running_rejects_invalid_v2_without_spawn(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cases: list[tuple[httpx.Response, type[Exception], tuple[str, ...]]] = [
        (
            _response(json_body={"version": "1.19.1"}),
            OpenCodeUnsupportedVersionError,
            ("v2", "/api/info", "1.19.1", "OPENCODE_PASSWORD", "OPENCODE_SERVER_PASSWORD"),
        ),
        (
            _response(status=200, body="<html>v1</html>", content_type="text/html"),
            OpenCodeUnsupportedVersionError,
            ("v2", "/api/info", "OPENCODE_PASSWORD", "OPENCODE_SERVER_PASSWORD"),
        ),
        (
            _response(status=200, body="not json"),
            OpenCodeUnsupportedVersionError,
            ("v2", "/api/info", "OPENCODE_PASSWORD", "OPENCODE_SERVER_PASSWORD"),
        ),
        (
            _response(status=401),
            OpenCodeAuthError,
            ("/api/info", "OPENCODE_PASSWORD", "OPENCODE_SERVER_PASSWORD"),
        ),
    ]
    for response, error_type, needles in cases:
        manager = OpenCodeServerManager(ServerConfig(password="super-secret"))
        _install_probe(monkeypatch, [response])
        spawn_calls: list[tuple[object, ...]] = []

        async def fail_spawn(
            *args: object,
            _calls: list[tuple[object, ...]] = spawn_calls,
            **kwargs: object,
        ) -> None:
            _calls.append(args)
            raise AssertionError("must not spawn on reachable invalid endpoint")

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fail_spawn)
        with caplog.at_level(logging.DEBUG), pytest.raises(error_type) as exc_info:
            await manager.ensure_running()
        message = str(exc_info.value)
        for needle in needles:
            assert needle in message
        assert "OPENCODE_SERVER_USERNAME" not in message
        assert "super-secret" not in message
        assert spawn_calls == []
        assert manager.is_owned is False
        for record in caplog.records:
            rendered = record.getMessage() + str(getattr(record, "__dict__", {}))
            assert "super-secret" not in rendered
        caplog.clear()


async def test_manager_ensure_running_adopts_valid_v2_without_spawn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = OpenCodeServerManager(ServerConfig(password="secret"))
    _install_probe(monkeypatch, [_response(json_body={"version": "2.6.6"})])
    spawn_calls: list[tuple[object, ...]] = []

    async def fail_spawn(*args: object, **kwargs: object) -> None:
        spawn_calls.append(args)
        raise AssertionError("adoption must not spawn")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fail_spawn)
    await manager.ensure_running()
    assert spawn_calls == []
    assert manager.is_owned is False


async def test_manager_ensure_running_spawns_after_unreachable_and_checks_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENCODE_SERVER_USERNAME", raising=False)
    monkeypatch.setattr(manager_module, "IS_WINDOWS", False)
    for first_item in (
        httpx.ConnectError("refused"),
        _response(status=500),
    ):
        manager = OpenCodeServerManager(
            ServerConfig(
                password="spawn-secret",
                binary="opencode",
                host="127.0.0.1",
                port=4096,
                directory=Path("C:/project"),
            )
        )
        _install_probe(
            monkeypatch,
            [first_item, _response(json_body={"version": "2.6.6"})],
        )
        calls: list[tuple[object, ...]] = []
        captured_kwargs: list[dict[str, object]] = []

        async def fake_exec(
            *args: object,
            _calls: list[tuple[object, ...]] = calls,
            _captured: list[dict[str, object]] = captured_kwargs,
            **kwargs: object,
        ) -> _FakeProcess:
            _calls.append(args)
            _captured.append(dict(kwargs))
            return _FakeProcess()

        async def no_sleep(_delay: float) -> None:
            return None

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
        monkeypatch.setattr(asyncio, "sleep", no_sleep)

        await manager.ensure_running()
        assert manager.is_owned is True
        assert calls == [("opencode", "serve", "--port", "4096", "--hostname", "127.0.0.1")]
        env = captured_kwargs[0]["env"]
        assert isinstance(env, dict)
        assert env["OPENCODE_PASSWORD"] == "spawn-secret"
        assert "OPENCODE_SERVER_USERNAME" not in env
        await manager.stop()

    assert manager.base_url == "http://127.0.0.1:4096"


def test_password_config_precedence_and_composition_default() -> None:
    assert (
        core_config.resolve_opencode_password(
            {"OPENCODE_PASSWORD": "p1", "OPENCODE_SERVER_PASSWORD": "p2"}
        )
        == "p1"
    )
    assert (
        core_config.resolve_opencode_password(
            {"OPENCODE_PASSWORD": "", "OPENCODE_SERVER_PASSWORD": "p2"}
        )
        == "p2"
    )
    assert core_config.resolve_opencode_password({"OPENCODE_SERVER_PASSWORD": "p2"}) == "p2"
    assert core_config.resolve_opencode_password({"OPENCODE_PASSWORD": "p1"}) == "p1"
    assert core_config.resolve_opencode_password({}) == ""

    assert hasattr(core_config, "OPENCODE_PASSWORD")
    assert hasattr(core_config, "OPENCODE_SERVER_PASSWORD")
    signature = inspect.signature(build_prompt_stack)
    assert signature.parameters["server_password"].default == core_config.OPENCODE_PASSWORD


async def test_manager_spawn_env_uses_resolved_legacy_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENCODE_SERVER_USERNAME", raising=False)
    monkeypatch.setattr(manager_module, "IS_WINDOWS", False)
    password = core_config.resolve_opencode_password({"OPENCODE_SERVER_PASSWORD": "legacy-secret"})
    manager = OpenCodeServerManager(
        ServerConfig(password=password, binary="opencode", directory=Path("C:/project"))
    )
    captured: dict[str, Any] = {}

    async def fake_exec(*args: object, **kwargs: object) -> _FakeProcess:
        captured["args"] = args
        captured["kwargs"] = kwargs
        return _FakeProcess()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    await manager.start()
    await asyncio.sleep(0)
    env = captured["kwargs"]["env"]
    assert env["OPENCODE_PASSWORD"] == "legacy-secret"
    assert "OPENCODE_SERVER_USERNAME" not in env
    assert captured["args"] == (
        "opencode",
        "serve",
        "--port",
        "4096",
        "--hostname",
        "127.0.0.1",
    )
    await manager.stop()


async def test_manager_probe_only_uses_configured_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = OpenCodeServerManager(ServerConfig(password="secret", host="127.0.0.1", port=4096))
    captured = _install_probe(
        monkeypatch,
        [_response(json_body={"version": "2.6.6"})],
    )
    await manager.ensure_running()
    assert captured["urls"] == ["http://127.0.0.1:4096/api/info"]
    assert manager.base_url == "http://127.0.0.1:4096"
    assert all("28894" not in url for url in captured["urls"])


def test_lifecycle_messages_and_unsupported_version_event(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.CRITICAL):
        lifecycle.log_startup_failure(
            OpenCodeUnsupportedVersionError("old server", version="1.19.1")
        )
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", "") == "opencode_server_unsupported_version"
    ]
    assert len(records) == 1
    assert getattr(records[0], "reported_version", None) == "1.19.1"
    assert "v2" in records[0].getMessage()
    assert "/api/info" in records[0].getMessage()
    assert "OPENCODE_PASSWORD" in records[0].getMessage()
    assert "OPENCODE_SERVER_USERNAME" not in records[0].getMessage()
    caplog.clear()

    lifecycle.log_startup_failure(OpenCodeServerConfigError("missing"))
    config_records = [
        record
        for record in caplog.records
        if getattr(record, "event", "") == "opencode_server_config_error"
    ]
    assert len(config_records) == 1
    assert "OPENCODE_PASSWORD" in config_records[0].getMessage()
    assert "OPENCODE_SERVER_PASSWORD" in config_records[0].getMessage()
    caplog.clear()

    lifecycle.log_startup_failure(OpenCodeUnavailableError("spawn failed"))
    startup_records = [
        record
        for record in caplog.records
        if getattr(record, "event", "") == "opencode_server_startup_failed"
    ]
    assert len(startup_records) == 1
    assert "/api/info" in startup_records[0].getMessage()
    assert "OPENCODE_SERVER_USERNAME" not in startup_records[0].getMessage()
