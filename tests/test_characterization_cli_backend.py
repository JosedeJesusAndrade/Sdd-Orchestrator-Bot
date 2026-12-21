"""Characterization: OpenCode CLI rollback backend (v2 NDJSON + argv).

Pins behavior not already covered by ``test_session_capture``: ignored event
types (reasoning/tool/step), error-event message extraction variants, non-dict
JSON lines falling back to raw stdout, session-id source precedence, full argv
ordering/prompt sanitization, and timeout/sink semantics.

Golden fixtures live in ``tests/characterization_fixtures.py`` (``V2_CLI_*``).
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from services.opencode_cli_backend import (
    OpenCodeCLIBackend,
    _extract_session_id,
    _parse_json_output,
)
from tests.characterization_fixtures import (
    V2_CLI_RUN_NDJSON,
    V2_SESSION_ID,
    v2_cli_event,
)

SID = V2_SESSION_ID


class _FakeProc:
    def __init__(
        self,
        *,
        stdout: bytes = b"",
        stderr: bytes = b"",
        returncode: int = 0,
    ) -> None:
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode

    async def communicate(self) -> tuple[bytes, bytes]:
        return (self._stdout, self._stderr)


def test_v2_run_ndjson_ignores_reasoning_tool_and_step_and_joins_text_blocks() -> None:
    text, session_id = _parse_json_output(V2_CLI_RUN_NDJSON)

    assert text == "Primer bloque\nSegundo bloque\n"
    assert session_id == SID


@pytest.mark.parametrize(
    "part",
    [
        {"error": "boom"},
        {"error": {"message": "boom"}},
        {"error": {"data": {"message": "boom"}}},
        {"message": "boom"},
    ],
)
def test_error_event_maps_human_message_without_text(part: dict[str, Any]) -> None:
    raw = v2_cli_event("error", part=part) + "\n"

    assert _parse_json_output(raw) == ("boom\n", SID)


def test_mixed_text_and_error_prefers_text_and_handles_top_level_error() -> None:
    raw = "\n".join(
        [
            v2_cli_event("error", part={"error": "boom"}),
            v2_cli_event("error", error={"message": "top-level also collected"}),
            v2_cli_event("text", part={"type": "text", "text": "Visible"}),
        ]
    )

    assert _parse_json_output(raw) == ("Visible\n", SID)


def test_non_object_json_line_falls_back_to_raw_stdout_with_regex_id() -> None:
    raw = "[1, 2, 3]\nses_inline12345678\n"

    text, session_id = _parse_json_output(raw)

    assert text == raw
    assert session_id == "ses_inline12345678"


def test_session_id_prefers_first_top_level_then_part_fallback() -> None:
    first = v2_cli_event("text", session_id="ses_first0001", part={"text": "A"})
    second = v2_cli_event("text", session_id="ses_second002", part={"text": "B"})
    assert _parse_json_output(first + "\n" + second + "\n") == ("A\nB\n", "ses_first0001")

    part_only = v2_cli_event(
        "text",
        session_id=None,
        part={"type": "text", "sessionID": "ses_part00001", "text": "Hola"},
    )
    assert _parse_json_output(part_only + "\n") == ("Hola\n", "ses_part00001")
    assert _extract_session_id("sin id") is None


async def test_execute_full_argv_order_env_workdir_and_ignored_delta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[tuple[str, ...], dict[str, Any]]] = []

    async def fake_exec(*args: str, **kwargs: Any) -> _FakeProc:
        calls.append((args, kwargs))
        return _FakeProc(stdout=b"", stderr=b"")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    delta_called: list[str] = []

    async def on_delta(text: str) -> None:
        delta_called.append(text)

    backend = OpenCodeCLIBackend("opencode", workdir="C:/default")
    result = await backend.execute(
        prompt="línea1\nlínea2",
        model="deepseek/deepseek-flash",
        session_id=SID,
        agent="sdd-orchestrator",
        workdir="C:/conv",
        source_label="telegram",
        timeout=9,
        on_delta=on_delta,
    )

    assert calls[0][0] == (
        "opencode",
        "run",
        "--format",
        "json",
        "--model",
        "deepseek/deepseek-flash",
        "--agent",
        "sdd-orchestrator",
        "--continue",
        "--session",
        SID,
        "[telegram] línea1 línea2",
    )
    assert calls[0][1]["cwd"] == "C:/conv"
    assert calls[0][1]["env"]["NO_COLOR"] == "1"
    assert result.stdout == ""
    assert delta_called == []


async def test_execute_nonzero_exit_still_parses_output_and_notifies_sink(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stdout = v2_cli_event("text", part={"type": "text", "text": "Hola"}) + "\n"

    async def fake_exec(*args: str, **kwargs: Any) -> _FakeProc:
        return _FakeProc(stdout=stdout.encode(), stderr=b"warning", returncode=2)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    seen: list[str] = []

    async def sink(session_id: str) -> None:
        seen.append(session_id)

    backend = OpenCodeCLIBackend("opencode", workdir=".")
    backend.set_session_id_sink(sink)
    result = await backend.execute(prompt="hola", model="m/n", session_id=None)

    assert result.returncode == 2
    assert result.stdout == "Hola\n"
    assert result.stderr == "warning"
    assert result.session_id == SID
    assert seen == [SID]


async def test_execute_timeout_returns_timed_out_result_and_cancels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_exec(*args: str, **kwargs: Any) -> _FakeProc:
        return _FakeProc()

    async def fake_wait_for(awaitable: Any, timeout: float) -> Any:
        if hasattr(awaitable, "close"):
            awaitable.close()
        raise TimeoutError

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(asyncio, "wait_for", fake_wait_for)
    cancelled: list[bool] = []

    backend = OpenCodeCLIBackend("opencode", workdir=".")
    monkeypatch.setattr(backend, "cancel", lambda: cancelled.append(True))

    result = await backend.execute(prompt="hola", model="m/n", session_id=None, timeout=7)

    assert result.timed_out is True
    assert result.returncode == -1
    assert result.stderr == "Timeout: el prompt tardó más de 7s."
    assert result.session_id is None
    assert cancelled == [True]


async def test_execute_sink_failure_is_tolerated(monkeypatch: pytest.MonkeyPatch) -> None:
    stdout = v2_cli_event("text", part={"type": "text", "text": "Hola"}) + "\n"

    async def fake_exec(*args: str, **kwargs: Any) -> _FakeProc:
        return _FakeProc(stdout=stdout.encode())

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    async def sinking(session_id: str) -> None:
        raise RuntimeError("disk full")

    backend = OpenCodeCLIBackend("opencode", workdir=".")
    backend.set_session_id_sink(sinking)

    result = await backend.execute(prompt="hola", model="m/n", session_id=None)

    assert result.stdout == "Hola\n"
    assert result.session_id == SID
