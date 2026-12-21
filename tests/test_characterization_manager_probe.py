"""Characterization: OpenCodeServerManager probe + spawn command gaps.

The existing manager suite mocks ``manager.health``; these tests pin the probe
itself (endpoint, Basic auth, 200-only/exception semantics) and the spawn
command edge cases (custom port, non-shim binaries, case-insensitive Windows
shim suffix). No process is spawned and no socket is opened.
"""

from __future__ import annotations

import base64
from typing import Any

import httpx
import pytest

import services.opencode_server.manager as manager_module
from services.opencode_server.manager import OpenCodeServerManager, ServerConfig


def _install_probe(
    monkeypatch: pytest.MonkeyPatch,
    *,
    status: int = 200,
    error: Exception | None = None,
) -> dict[str, Any]:
    captured: dict[str, Any] = {}

    class _FakeAsyncClient:
        def __init__(self, **kwargs: Any) -> None:
            captured["kwargs"] = kwargs

        async def __aenter__(self) -> _FakeAsyncClient:
            return self

        async def __aexit__(self, *args: Any) -> bool:
            return False

        async def get(self, url: str) -> Any:
            captured["url"] = url
            if error is not None:
                raise error
            return type("_Response", (), {"status_code": status})()

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    return captured


async def test_health_probe_v1_endpoint_auth_and_status_only_200(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = OpenCodeServerManager(
        ServerConfig(password="super-secret", host="127.0.0.1", port=4096)
    )
    for status, expected in ((200, True), (401, False), (404, False), (500, False)):
        captured = _install_probe(monkeypatch, status=status)
        assert await manager.health() is expected
        assert captured["url"] == "http://127.0.0.1:4096/global/health"
        await manager.stop()

    # Basic auth is opencode:<password> and the probe budget is bounded.
    captured = _install_probe(monkeypatch, status=200)
    assert await manager.health() is True
    auth = captured["kwargs"]["auth"]
    request = httpx.Request("GET", "http://127.0.0.1:4096/global/health")
    authorized = next(auth.auth_flow(request))
    expected_header = "Basic " + base64.b64encode(b"opencode:super-secret").decode()
    assert authorized.headers["Authorization"] == expected_header


async def test_health_probe_transport_error_is_unhealthy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = OpenCodeServerManager(ServerConfig(password="secret"))
    _install_probe(monkeypatch, error=httpx.ConnectError("refused"))

    assert await manager.health() is False


def test_build_command_custom_port_non_shim_and_case_insensitive_cmd_wrap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(manager_module, "IS_WINDOWS", True)
    manager = OpenCodeServerManager(
        ServerConfig(
            password="secret",
            binary="opencode.exe",
            host="127.0.0.1",
            port=5555,
        )
    )
    assert manager._build_command() == [
        "opencode.exe",
        "serve",
        "--port",
        "5555",
        "--hostname",
        "127.0.0.1",
    ]

    upper_shim = OpenCodeServerManager(
        ServerConfig(password="secret", binary=r"C:\npm\opencode.CMD", port=5555)
    )
    assert upper_shim._build_command() == [
        "cmd",
        "/c",
        r"C:\npm\opencode.CMD",
        "serve",
        "--port",
        "5555",
        "--hostname",
        "127.0.0.1",
    ]

    monkeypatch.setattr(manager_module, "IS_WINDOWS", False)
    posix = OpenCodeServerManager(ServerConfig(password="secret", binary="opencode.cmd"))
    assert posix._build_command() == [
        "opencode.cmd",
        "serve",
        "--port",
        "4096",
        "--hostname",
        "127.0.0.1",
    ]
