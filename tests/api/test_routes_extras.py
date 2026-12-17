"""Core-backed extras router tests: /v1 transcriptions, PR, reset, projects, health."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi.testclient import TestClient

import api.routers.extras as extras_module
from api.app import create_app
from api.keys import mint_conversation_key
from api.tokens import TokenStore
from gateway.in_process import InProcessGateway
from services.conversation import ConversationKey
from services.health_service import HealthSnapshot
from services.pull_request_service import (
    NothingToCommitError,
    PullRequestError,
    PullRequestResult,
)
from services.session_store import SessionStore
from services.workdir_service import WorkdirService
from tests.api.support import auth, fake_core, make_settings


def _build(
    core: Any,
    tmp_path: Path,
    *,
    request_timeout: float | None = None,
) -> tuple[TestClient, str, ConversationKey]:
    settings = make_settings(tmp_path)
    if request_timeout is not None:
        settings = replace(settings, request_timeout=request_timeout)
    store = TokenStore(settings.tokens_path)
    token, client_id = store.issue()
    cid = mint_conversation_key(client_id)
    app = create_app(cast(Any, core), settings, token_store=store)
    return TestClient(app), token, cid


class _FakeTranscription:
    def __init__(self, result: str | None = "hola mundo", *, delay: float = 0.0) -> None:
        self.result = result
        self.delay = delay
        self.calls: list[tuple[str, Any]] = []
        self.last_path = ""
        self.file_existed = False
        self.seen_bytes = b""

    async def transcribe(self, file_path: str, key: Any = None) -> str | None:
        self.calls.append((file_path, key))
        self.last_path = file_path
        path = Path(file_path)
        self.file_existed = path.exists()
        self.seen_bytes = path.read_bytes() if self.file_existed else b""
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.result


class _FakePullRequests:
    def __init__(
        self,
        *,
        result: PullRequestResult | None = None,
        error: Exception | None = None,
        branch_name: str = "feature/test-1234",
    ) -> None:
        self.result = result or PullRequestResult(
            branch="feature/test-abcd",
            title="T",
            url="https://github.com/acme/repo/pull/1",
            output="created",
        )
        self.error = error
        self.branch_name = branch_name
        self.new_branch_calls: list[str] = []
        self.create_calls: list[tuple[Any, str, str | None]] = []

    def new_branch_name(self, title: str) -> str:
        self.new_branch_calls.append(title)
        return self.branch_name

    async def create(
        self,
        conversation_key: ConversationKey,
        title: str,
        *,
        branch_name: str | None = None,
    ) -> PullRequestResult:
        self.create_calls.append((conversation_key, title, branch_name))
        if self.error is not None:
            raise self.error
        return self.result


class _FakeHealth:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, Any]] = []

    async def snapshot(
        self, conversation_id: Any, *, connectivity_probe: Any = None
    ) -> HealthSnapshot:
        self.calls.append((conversation_id, connectivity_probe))
        return HealthSnapshot(
            version="1.2.3",
            uptime_seconds=7,
            python="3.13",
            connected=None,
            bot_user="?",
            oc_session_count=2,
            workdir="C:/work",
            model="deepseek/deepseek-flash",
        )


class _SettingsStore:
    def __init__(self, settings: dict[str, Any] | None = None) -> None:
        self.settings = dict(settings or {})
        self.set_calls: list[tuple[Any, str, Any]] = []

    async def get_chat_setting(
        self, conversation_id: Any, key: str, default: Any = None
    ) -> Any:
        return self.settings.get(key, default)

    async def set_chat_setting(
        self, conversation_id: Any, key: str, value: Any
    ) -> None:
        self.settings[key] = value
        self.set_calls.append((conversation_id, key, value))


def _project(root: Path, name: str, *, git_file: bool = False) -> Path:
    project = root / name
    project.mkdir(parents=True)
    if git_file:
        (project / ".git").write_text("gitdir: ../.git/worktrees/x", encoding="utf-8")
    else:
        (project / ".git").mkdir()
    return project


def _response_ref(client: TestClient, path: str, method: str) -> str:
    spec = cast(Any, client.app).openapi()
    operation = spec["paths"][path][method.lower()]
    content = operation["responses"]["200"]["content"]
    schema = next(
        value["schema"]
        for key, value in content.items()
        if key.startswith("application/json")
    )
    return str(schema.get("$ref", ""))


# ── Transcriptions ─────────────────────────────────────────────────────


def test_transcription_multipart_upload_returns_text_and_cleans_temp(
    tmp_path: Path,
) -> None:
    service = _FakeTranscription("hola mundo")
    client, token, cid = _build(fake_core(transcription_service=service), tmp_path)

    with client:
        response = client.post(
            "/v1/transcriptions",
            files={"audio": ("voice.ogg", b"audio-bytes", "audio/ogg")},
            headers=auth(token),
        )

    assert response.status_code == 200
    assert response.json() == {"text": "hola mundo"}
    assert service.calls[0][1] == cid
    assert service.last_path.endswith(".ogg")
    assert service.file_existed is True
    assert service.seen_bytes == b"audio-bytes"
    assert not Path(service.last_path).exists()


def test_transcription_raw_bytes_upload_with_filename(tmp_path: Path) -> None:
    service = _FakeTranscription("texto")
    client, token, _cid = _build(fake_core(transcription_service=service), tmp_path)

    with client:
        response = client.post(
            "/v1/transcriptions",
            content=b"raw-audio",
            headers={
                **auth(token),
                "Content-Type": "audio/ogg",
                "X-Filename": "note.ogg",
            },
        )

    assert response.status_code == 200
    assert response.json() == {"text": "texto"}
    assert service.seen_bytes == b"raw-audio"


def test_transcription_requires_audio(tmp_path: Path) -> None:
    service = _FakeTranscription()
    client, token, _cid = _build(fake_core(transcription_service=service), tmp_path)

    with client:
        response = client.post("/v1/transcriptions", headers=auth(token))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"
    assert response.json()["error"]["kind"] == "validation"
    assert service.calls == []


def test_transcription_rejects_oversized_upload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(extras_module, "MAX_TRANSCRIPTION_UPLOAD_BYTES", 4)
    service = _FakeTranscription()
    client, token, _cid = _build(fake_core(transcription_service=service), tmp_path)

    with client:
        response = client.post(
            "/v1/transcriptions", content=b"12345", headers=auth(token)
        )

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"
    assert service.calls == []


def test_transcription_timeout_is_bounded(tmp_path: Path) -> None:
    service = _FakeTranscription(delay=1.0)
    client, token, _cid = _build(
        fake_core(transcription_service=service), tmp_path, request_timeout=0.01
    )

    with client:
        response = client.post(
            "/v1/transcriptions", content=b"audio", headers=auth(token)
        )

    assert response.status_code == 504
    assert response.json()["error"]["code"] == "timeout"
    assert not Path(service.last_path).exists()


def test_transcription_none_is_returned_as_null_text(tmp_path: Path) -> None:
    service = _FakeTranscription(result=None)
    client, token, _cid = _build(fake_core(transcription_service=service), tmp_path)

    with client:
        response = client.post(
            "/v1/transcriptions", content=b"audio", headers=auth(token)
        )

    assert response.status_code == 200
    assert response.json() == {"text": None}


# ── Pull requests ──────────────────────────────────────────────────────


def test_pull_request_branch_name(tmp_path: Path) -> None:
    service = _FakePullRequests(branch_name="feature/x-1234")
    client, token, _cid = _build(fake_core(pull_request_service=service), tmp_path)

    with client:
        response = client.post(
            "/v1/pull-requests/branch-name",
            json={"title": "X"},
            headers=auth(token),
        )

    assert response.status_code == 200
    assert response.json() == {"branch_name": "feature/x-1234"}
    assert service.new_branch_calls == ["X"]


def test_pull_request_branch_name_rejects_blank_title(tmp_path: Path) -> None:
    service = _FakePullRequests()
    client, token, _cid = _build(fake_core(pull_request_service=service), tmp_path)

    with client:
        response = client.post(
            "/v1/pull-requests/branch-name",
            json={"title": "  "},
            headers=auth(token),
        )

    assert response.status_code == 422
    assert service.new_branch_calls == []


def test_pull_request_created_outcome(tmp_path: Path) -> None:
    service = _FakePullRequests()
    client, token, cid = _build(fake_core(pull_request_service=service), tmp_path)

    with client:
        response = client.post(
            "/v1/pull-requests", json={"title": "T"}, headers=auth(token)
        )

    assert response.status_code == 200
    assert response.json() == {
        "created": True,
        "nothing_to_commit": False,
        "title": "T",
        "url": "https://github.com/acme/repo/pull/1",
        "output": "created",
        "branch_name": "feature/test-abcd",
        "error_stage": None,
        "error_detail": "",
    }
    assert service.create_calls == [(cid, "T", None)]


def test_pull_request_nothing_to_commit_outcome(tmp_path: Path) -> None:
    service = _FakePullRequests(error=NothingToCommitError("working tree clean"))
    client, token, _cid = _build(fake_core(pull_request_service=service), tmp_path)

    with client:
        response = client.post(
            "/v1/pull-requests",
            json={"title": "T", "branch_name": "feature/x"},
            headers=auth(token),
        )

    assert response.status_code == 200
    body = response.json()
    assert body["nothing_to_commit"] is True
    assert body["created"] is False
    assert body["branch_name"] == "feature/x"
    assert body["error_stage"] is None


def test_pull_request_error_outcome(tmp_path: Path) -> None:
    service = _FakePullRequests(error=PullRequestError("push", "push failed"))
    client, token, _cid = _build(fake_core(pull_request_service=service), tmp_path)

    with client:
        response = client.post(
            "/v1/pull-requests", json={"title": "T"}, headers=auth(token)
        )

    assert response.status_code == 200
    body = response.json()
    assert body["created"] is False
    assert body["error_stage"] == "push"
    assert body["error_detail"] == "push failed"


# ── Active session reset ───────────────────────────────────────────────


def test_reset_active_session_preserves_name_and_model(tmp_path: Path) -> None:
    session_store = SessionStore(tmp_path / "sessions.json")
    client, token, cid = _build(fake_core(session_store=session_store), tmp_path)
    payload = {
        str(cid): {
            "active": "chat-1",
            "model": "deepseek/deepseek-flash",
            "sessions": {
                "chat-1": {
                    "id": "ses_live",
                    "title": "chat-1",
                    "created": "2026-05-19T00:00:00+00:00",
                    "last_used": None,
                    "prompt_count": 4,
                }
            },
        }
    }
    (tmp_path / "sessions.json").write_text(json.dumps(payload), encoding="utf-8")

    with client:
        response = client.post("/v1/sessions/active/reset", headers=auth(token))

    assert response.status_code == 200
    assert response.json() == {"name": "chat-1"}
    data = json.loads((tmp_path / "sessions.json").read_text(encoding="utf-8"))
    bucket = data[str(cid)]
    assert bucket["model"] == "deepseek/deepseek-flash"
    assert bucket["active"] == "chat-1"
    assert bucket["sessions"]["chat-1"]["title"] == "chat-1"
    assert bucket["sessions"]["chat-1"]["id"] is None
    assert bucket["sessions"]["chat-1"]["prompt_count"] == 0


def test_reset_active_session_defaults_when_no_active(tmp_path: Path) -> None:
    session_store = SessionStore(tmp_path / "sessions.json")
    client, token, _cid = _build(fake_core(session_store=session_store), tmp_path)

    with client:
        response = client.post("/v1/sessions/active/reset", headers=auth(token))

    assert response.status_code == 200
    assert response.json() == {"name": "default"}


# ── Workdir projects ───────────────────────────────────────────────────


def test_workdir_projects_list_and_switch(tmp_path: Path) -> None:
    projects = tmp_path / "projects"
    projects.mkdir()
    _project(projects, "Alpha Project")
    beta = _project(projects, "beta")
    store = _SettingsStore({"workdir": str(beta)})
    service = WorkdirService(store, root=projects)
    client, token, cid = _build(fake_core(workdir_service=service), tmp_path)

    with client:
        listed = client.get("/v1/workdir/projects", headers=auth(token))
        switched = client.post(
            "/v1/workdir/projects/switch",
            json={"query": "alpha"},
            headers=auth(token),
        )

    assert listed.status_code == 200
    listing = listed.json()
    assert listing["root"] == str(projects)
    assert listing["current"] == str(beta)
    assert listing["error"] is None
    entries = {entry["alias"]: entry for entry in listing["entries"]}
    assert entries["alpha"]["name"] == "Alpha Project"
    assert entries["alpha"]["is_current"] is False
    assert entries["beta"]["is_current"] is True

    assert switched.status_code == 200
    result = switched.json()
    assert result["query"] == "alpha"
    assert result["found"] is True
    assert result["entry"]["alias"] == "alpha"
    assert result["error"] is None
    assert store.set_calls == [(cid, "workdir", str(projects / "Alpha Project"))]


def test_workdir_projects_root_missing_is_discriminated_error(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    service = WorkdirService(_SettingsStore(), root=missing)
    client, token, _cid = _build(fake_core(workdir_service=service), tmp_path)

    with client:
        listed = client.get("/v1/workdir/projects", headers=auth(token))
        switched = client.post(
            "/v1/workdir/projects/switch",
            json={"query": "x"},
            headers=auth(token),
        )

    assert listed.status_code == 200
    assert listed.json()["entries"] == []
    assert listed.json()["error"]["kind"] == "root_not_found"
    assert listed.json()["error"]["root"] == str(missing)
    assert switched.status_code == 200
    assert switched.json()["found"] is False
    assert switched.json()["error"]["kind"] == "root_not_found"


def test_workdir_projects_ambiguous_and_not_found(tmp_path: Path) -> None:
    projects = tmp_path / "projects"
    projects.mkdir()
    _project(projects, "alpha-one")
    _project(projects, "alpha-two")
    service = WorkdirService(_SettingsStore(), root=projects)
    client, token, _cid = _build(fake_core(workdir_service=service), tmp_path)

    with client:
        ambiguous = client.post(
            "/v1/workdir/projects/switch",
            json={"query": "alpha-"},
            headers=auth(token),
        )
        missing = client.post(
            "/v1/workdir/projects/switch",
            json={"query": "zzz"},
            headers=auth(token),
        )

    assert ambiguous.status_code == 200
    assert ambiguous.json()["found"] is False
    assert ambiguous.json()["candidates"] == ["alpha-one", "alpha-two"]
    assert ambiguous.json()["error"]["kind"] == "ambiguous"
    assert ambiguous.json()["error"]["candidates"] == ["alpha-one", "alpha-two"]

    assert missing.status_code == 200
    assert missing.json()["found"] is False
    assert missing.json()["error"]["kind"] == "not_found"
    assert missing.json()["error"]["query"] == "zzz"


# ── Health snapshot ────────────────────────────────────────────────────


def test_health_snapshot_returns_core_dto(tmp_path: Path) -> None:
    health = _FakeHealth()
    client, token, cid = _build(fake_core(health_service=health), tmp_path)

    with client:
        response = client.get("/v1/health/snapshot", headers=auth(token))

    assert response.status_code == 200
    assert response.json() == {
        "version": "1.2.3",
        "uptime_seconds": 7,
        "python": "3.13",
        "connected": None,
        "bot_user": "?",
        "oc_session_count": 2,
        "workdir": "C:/work",
        "model": "deepseek/deepseek-flash",
    }
    assert health.calls == [(cid, None)]


# ── Contracts + parity ─────────────────────────────────────────────────


def test_extras_routes_declare_single_source_response_models(tmp_path: Path) -> None:
    client, _token, _cid = _build(fake_core(), tmp_path)
    expected = [
        ("POST", "/v1/transcriptions", "TranscriptionOut"),
        ("POST", "/v1/pull-requests/branch-name", "PullRequestBranchNameOut"),
        ("POST", "/v1/pull-requests", "PullRequestOutcomeOut"),
        ("POST", "/v1/sessions/active/reset", "ResetActiveOut"),
        ("GET", "/v1/workdir/projects", "ProjectsSnapshotOut"),
        ("POST", "/v1/workdir/projects/switch", "ResolveResultOut"),
        ("GET", "/v1/health/snapshot", "HealthSnapshotOut"),
    ]
    for method, path, model in expected:
        assert _response_ref(client, path, method).endswith(f"/{model}"), (method, path)


async def test_extras_semantics_parity_with_in_process_gateway(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    token_store = TokenStore(settings.tokens_path)
    token, client_id = token_store.issue()
    cid = mint_conversation_key(client_id)
    session_store = SessionStore(tmp_path / "sessions.json")
    payload = {
        str(cid): {
            "active": "chat-1",
            "sessions": {
                "chat-1": {
                    "id": "ses_live",
                    "title": "chat-1",
                    "created": "2026-05-19T00:00:00+00:00",
                    "last_used": None,
                    "prompt_count": 0,
                }
            },
        }
    }
    (tmp_path / "sessions.json").write_text(json.dumps(payload), encoding="utf-8")
    transcription = _FakeTranscription("hola")
    pull_requests = _FakePullRequests()
    health = _FakeHealth()
    core = fake_core(
        session_store=session_store,
        transcription_service=transcription,
        pull_request_service=pull_requests,
        health_service=health,
    )
    app = create_app(cast(Any, core), settings, token_store=token_store)
    gateway = InProcessGateway(cast(Any, core), cid)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        headers = auth(token)

        health_response = await http.get("/v1/health/snapshot", headers=headers)
        assert health_response.json() == (await gateway.health_probe()).model_dump()

        branch_response = await http.post(
            "/v1/pull-requests/branch-name",
            json={"title": "T"},
            headers=headers,
        )
        assert branch_response.json()["branch_name"] == await gateway.new_branch_name("T")

        pr_response = await http.post(
            "/v1/pull-requests", json={"title": "T"}, headers=headers
        )
        assert pr_response.json() == (
            await gateway.create_pull_request("T")
        ).model_dump()

        transcription_response = await http.post(
            "/v1/transcriptions",
            content=b"audio",
            headers={**headers, "Content-Type": "audio/ogg"},
        )
        assert transcription_response.json() == {
            "text": await gateway.transcribe(b"audio")
        }

        reset_response = await http.post(
            "/v1/sessions/active/reset", headers=headers
        )
        assert reset_response.json() == {"name": await gateway.reset_active_session()}
