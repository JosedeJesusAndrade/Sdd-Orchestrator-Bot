"""Settings router tests (task 5.9 / R-SETTINGS-01)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from services.conversation import ConversationKey
from services.settings_service import (
    SETTINGS_KEYS,
    ChatSettings,
    InvalidSettingValueError,
    UnknownSettingError,
)
from tests.api.support import auth, build_client, fake_core


class FakeSettingsService:
    def __init__(self) -> None:
        self.set_calls: list[tuple[str, object]] = []

    async def get(self, cid: ConversationKey) -> ChatSettings:
        return ChatSettings(
            model="deepseek/deepseek-flash",
            timeout=30,
            workdir="C:/work",
            provider="opencode",
        )

    async def set(self, cid: ConversationKey, key: str, value: str) -> str | int:
        self.set_calls.append((key, value))
        if key not in SETTINGS_KEYS:
            raise UnknownSettingError(key)
        if key == "timeout":
            try:
                seconds = int(value)
            except ValueError as exc:
                raise InvalidSettingValueError(value) from exc
            if seconds <= 0:
                raise InvalidSettingValueError("timeout must be positive")
            return seconds
        return value


def _core() -> tuple[Any, FakeSettingsService]:
    service = FakeSettingsService()
    return fake_core(settings_service=service), service


def test_get_settings(tmp_path: Path) -> None:
    core, _service = _core()
    client, _store, token, _cid = build_client(core, tmp_path)
    with client:
        response = client.get("/v1/settings", headers=auth(token))
    assert response.status_code == 200
    assert response.json() == {
        "model": "deepseek/deepseek-flash",
        "timeout": 30,
        "workdir": "C:/work",
        "provider": "opencode",
    }


def test_update_scalar_setting(tmp_path: Path) -> None:
    core, service = _core()
    client, _store, token, _cid = build_client(core, tmp_path)
    with client:
        response = client.put(
            "/v1/settings/timeout", json={"value": 45}, headers=auth(token)
        )
    assert response.status_code == 200
    assert response.json() == {"key": "timeout", "value": 45}
    assert service.set_calls == [("timeout", "45")]


def test_invalid_timeout_is_422(tmp_path: Path) -> None:
    core, _service = _core()
    client, _store, token, _cid = build_client(core, tmp_path)
    with client:
        response = client.put(
            "/v1/settings/timeout", json={"value": "abc"}, headers=auth(token)
        )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_value"
    assert response.json()["error"]["kind"] == "settings"


def test_unknown_setting_is_422(tmp_path: Path) -> None:
    core, _service = _core()
    client, _store, token, _cid = build_client(core, tmp_path)
    with client:
        response = client.put(
            "/v1/settings/nonsense", json={"value": "x"}, headers=auth(token)
        )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_value"


def test_non_scalar_value_is_rejected_before_the_service(tmp_path: Path) -> None:
    core, service = _core()
    client, _store, token, _cid = build_client(core, tmp_path)
    with client:
        response = client.put(
            "/v1/settings/model", json={"value": {"nested": 1}}, headers=auth(token)
        )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"
    assert response.json()["error"]["kind"] == "validation"
    assert service.set_calls == []
