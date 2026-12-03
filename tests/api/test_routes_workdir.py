"""Workdir explorer router tests (task 5.8 / R-WORKDIR-01/02/03)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from services.conversation import ConversationKey
from services.effective_workdir import WorkdirResolution, WorkdirSource
from services.workdir_contract import DirectoryEntry, DirectoryListing
from services.workdir_failures import WorkdirFailure, WorkdirFailureKind
from tests.api.support import auth, build_client, fake_core


def _entry(name: str = "work") -> DirectoryEntry:
    return DirectoryEntry(
        name=name,
        path=Path("C:/work") / name,
        is_dir=True,
        is_git=False,
        is_symlink=False,
    )


def _listing() -> DirectoryListing:
    return DirectoryListing(
        path=Path("C:/work"),
        parent=Path("C:/"),
        entries=(_entry("sub"),),
        ancestors=(Path("C:/"), Path("C:/work")),
        is_git=True,
        is_writable=True,
    )


class FakeWorkdirService:
    def __init__(self, listing_result: object | None = None, mutation_result: object | None = None) -> None:
        self._listing_result = listing_result if listing_result is not None else _listing()
        self._mutation_result = mutation_result if mutation_result is not None else _entry()
        self.calls: list[tuple[str, object]] = []

    def roots(self) -> tuple[Path, ...]:
        return (Path.home(),)

    async def recent(self, cid: ConversationKey) -> tuple[Path, ...]:
        return (Path("C:/recent"),)

    async def current(self, cid: ConversationKey) -> Path:
        return Path("C:/work")

    async def ancestors(self, path: Path | str) -> tuple[Path, ...] | WorkdirFailure:
        return (Path("C:/"), Path(str(path)))

    async def list_dir(self, path: Path | str) -> DirectoryListing | WorkdirFailure:
        self.calls.append(("list_dir", str(path)))
        return self._listing_result  # type: ignore[return-value]

    async def select(
        self, cid: ConversationKey, path: Path | str
    ) -> DirectoryEntry | WorkdirFailure:
        self.calls.append(("select", str(path)))
        return self._mutation_result  # type: ignore[return-value]

    async def create_child(self, parent: Path | str, name: str) -> DirectoryEntry | WorkdirFailure:
        self.calls.append(("create_child", (str(parent), name)))
        return self._mutation_result  # type: ignore[return-value]

    async def rename(self, path: Path | str, name: str) -> DirectoryEntry | WorkdirFailure:
        self.calls.append(("rename", (str(path), name)))
        return self._mutation_result  # type: ignore[return-value]

    async def delete(self, path: Path | str) -> DirectoryEntry | WorkdirFailure:
        self.calls.append(("delete", str(path)))
        return self._mutation_result  # type: ignore[return-value]


class FakeEffectiveWorkdir:
    async def resolve(self, cid: ConversationKey) -> WorkdirResolution:
        return WorkdirResolution(
            path=Path("C:/work"), source=WorkdirSource.SETTING, mismatch=False
        )


def _core(
    listing_result: object | None = None, mutation_result: object | None = None
) -> tuple[Any, FakeWorkdirService]:
    service = FakeWorkdirService(listing_result, mutation_result)
    return (
        fake_core(workdir_service=service, effective_workdir=FakeEffectiveWorkdir()),
        service,
    )


def test_workdir_summary(tmp_path: Path) -> None:
    core, _service = _core()
    client, _store, token, _cid = build_client(core, tmp_path)
    with client:
        response = client.get("/v1/workdir", headers=auth(token))
    assert response.status_code == 200
    body = response.json()
    assert body["current"] == str(Path("C:/work"))
    assert body["workdir"] == str(Path("C:/work"))
    assert body["recent"] == [str(Path("C:/recent"))]
    assert body["roots"]


def test_list_directory(tmp_path: Path) -> None:
    core, _service = _core()
    client, _store, token, _cid = build_client(core, tmp_path)
    with client:
        response = client.get("/v1/workdir/list?path=C:/work", headers=auth(token))
    assert response.status_code == 200
    assert response.json()["entries"][0]["name"] == "sub"


def test_list_escape_is_403(tmp_path: Path) -> None:
    failure = WorkdirFailure(kind=WorkdirFailureKind.SYMLINK_ESCAPE, path=Path("C:/etc"))
    core, _service = _core(listing_result=failure)
    client, _store, token, _cid = build_client(core, tmp_path)
    with client:
        response = client.get("/v1/workdir/list?path=C:/etc", headers=auth(token))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
    assert response.json()["error"]["kind"] == "workdir"


def test_list_bad_input_is_400(tmp_path: Path) -> None:
    failure = WorkdirFailure(kind=WorkdirFailureKind.NOT_FOUND, path=Path("C:/missing"))
    core, _service = _core(listing_result=failure)
    client, _store, token, _cid = build_client(core, tmp_path)
    with client:
        response = client.get("/v1/workdir/list?path=C:/missing", headers=auth(token))
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "workdir_error"


def test_explorer_mutations(tmp_path: Path) -> None:
    core, service = _core()
    client, _store, token, _cid = build_client(core, tmp_path)
    with client:
        selected = client.post(
            "/v1/workdir/select", json={"path": "C:/work"}, headers=auth(token)
        )
        created = client.post(
            "/v1/workdir/create",
            json={"parent": "C:/work", "name": "new"},
            headers=auth(token),
        )
        renamed = client.post(
            "/v1/workdir/rename",
            json={"path": "C:/work/old", "name": "new"},
            headers=auth(token),
        )
        deleted = client.delete("/v1/workdir?path=C:/work/empty", headers=auth(token))
    assert selected.status_code == 200
    assert created.status_code == 200
    assert renamed.status_code == 200
    assert deleted.status_code == 200
    assert [call[0] for call in service.calls] == [
        "select",
        "create_child",
        "rename",
        "delete",
    ]


def test_create_invalid_is_4xx(tmp_path: Path) -> None:
    failure = WorkdirFailure(kind=WorkdirFailureKind.INVALID_NAME, path=Path("C:/work"))
    core, _service = _core(mutation_result=failure)
    client, _store, token, _cid = build_client(core, tmp_path)
    with client:
        response = client.post(
            "/v1/workdir/create",
            json={"parent": "C:/work", "name": ".."},
            headers=auth(token),
        )
    assert response.status_code == 400
    assert response.json()["error"]["kind"] == "workdir"
