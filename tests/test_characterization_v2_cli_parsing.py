"""Characterization: OpenCode v2 CLI backend NDJSON parsing and argv.

Unit coverage of the pure ``services.opencode_v2.cli.parse_run_output`` seam
(text blocks, ignored event types, top-level v2 error, mixed text+error,
malformed raw fallback + regex id) and the CLI backend execution contract
(argv, ``--continue --session``, env/cwd, timeout, sink tolerance).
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
from services.opencode_v2.cli import extract_session_id, parse_run_output
from tests.characterization_fixtures import (
    V2_CLI_ERROR_NDJSON,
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


def test_v2_ndjson_text_blocks_and_ignored_event_types() -> None:
    raw = (
        V2_CLI_RUN_NDJSON
        + v2_cli_event("text", part={"type": "text", "text": "Tercer bloque"})
        + "\n"
    )

    assert parse_run_output(raw) == ("Primer bloque\nSegundo bloque\nTercer bloque\n", SID)


@pytest.mark.parametrize(
    "error",
    [
        {"type": "ProviderError", "message": "boom", "data": {"message": "secondary"}},
        {"type": "ProviderError", "data": {"message": "boom"}},
        "boom",
    ],
)
def test_v2_top_level_error_uses_error_message_and_fallbacks(error: dict[str, Any] | str) -> None:
    raw = v2_cli_event("error", error=error) + "\n"

    assert parse_run_output(raw) == ("boom\n", SID)


def test_v2_top_level_error_fixture_without_part() -> None:
    assert parse_run_output(V2_CLI_ERROR_NDJSON) == ("boom\n", SID)


def test_v2_mixed_text_and_top_level_error_prefers_visible_text() -> None:
    raw = (
        V2_CLI_ERROR_NDJSON + v2_cli_event("text", part={"type": "text", "text": "Visible"}) + "\n"
    )

    assert parse_run_output(raw) == ("Visible\n", SID)


def test_v2_malformed_and_non_object_lines_fall_back_to_raw_with_regex_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    malformed = "not ndjson ses_abcdefgh1234\n"
    non_object = "[1, 2, 3]\n"

    for raw, expected_id in ((malformed, "ses_abcdefgh1234"), (non_object, None)):
        with caplog.at_level("WARNING"):
            text, session_id = parse_run_output(raw)
        assert text == raw
        assert session_id == expected_id
    assert (
        sum(getattr(record, "event", "") == "json_output_parse_failed" for record in caplog.records)
        == 2
    )


def test_v2_session_id_first_top_level_then_part_then_regex() -> None:
    first = v2_cli_event("text", session_id="ses_first0001", part={"text": "A"})
    second = v2_cli_event("text", session_id="ses_second002", part={"text": "B"})
    assert parse_run_output(first + "\n" + second + "\n") == ("A\nB\n", "ses_first0001")

    part_only = v2_cli_event(
        "text",
        session_id=None,
        part={"type": "text", "sessionID": "ses_part00001", "text": "Hola"},
    )
    assert parse_run_output(part_only + "\n") == ("Hola\n", "ses_part00001")

    regex_only = v2_cli_event("text", session_id=None, part={"type": "text", "text": "Hola"})
    assert parse_run_output(regex_only + "\n") == ("Hola\n", None)
    with_regex = v2_cli_event(
        "text",
        session_id=None,
        part={"type": "text", "text": "Hola"},
        meta={"session": "ses_abc12345"},
    )
    assert parse_run_output(with_regex + "\n") == ("Hola\n", "ses_abc12345")


def test_v2_empty_stdout_is_silent(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("WARNING"):
        assert parse_run_output("") == ("", None)
        assert parse_run_output("   \n") == ("", None)
    assert caplog.records == []


def test_backend_parser_wrappers_delegate_to_pure_v2_seam() -> None:
    assert _parse_json_output(V2_CLI_RUN_NDJSON) == parse_run_output(V2_CLI_RUN_NDJSON)
    assert _extract_session_id("x ses_abcdefgh1234 y") == extract_session_id("x ses_abcdefgh1234 y")
    assert _extract_session_id("sin id") is None


async def test_execute_v2_argv_continue_session_and_flattened_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[tuple[str, ...], dict[str, Any]]] = []

    async def fake_exec(*args: str, **kwargs: Any) -> _FakeProc:
        calls.append((args, kwargs))
        return _FakeProc(stdout=V2_CLI_RUN_NDJSON.encode())

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    backend = OpenCodeCLIBackend("opencode", workdir="C:/default")
    result = await backend.execute(
        prompt="línea1\nlínea2",
        model="deepseek/deepseek-flash#high",
        session_id=SID,
        agent="sdd-orchestrator",
        workdir="C:/conv",
        source_label="telegram",
        timeout=9,
    )

    argv = calls[0][0]
    assert argv == (
        "opencode",
        "run",
        "--format",
        "json",
        "--model",
        "deepseek/deepseek-flash#high",
        "--agent",
        "sdd-orchestrator",
        "--continue",
        "--session",
        SID,
        "[telegram] línea1 línea2",
    )
    assert "--thinking" not in argv
    assert "--auto" not in argv
    assert calls[0][1]["cwd"] == "C:/conv"
    assert calls[0][1]["env"]["NO_COLOR"] == "1"
    assert result.stdout == "Primer bloque\nSegundo bloque\n"
    assert result.session_id == SID


async def test_execute_v2_timeout_returns_timed_out_and_cancels(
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


async def test_execute_v2_sink_failure_is_tolerated(monkeypatch: pytest.MonkeyPatch) -> None:
    stdout = v2_cli_event("text", part={"type": "text", "text": "Hola"}) + "\n"

    async def fake_exec(*args: str, **kwargs: Any) -> _FakeProc:
        return _FakeProc(stdout=stdout.encode(), returncode=1)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    async def sinking(session_id: str) -> None:
        raise RuntimeError("disk full")

    backend = OpenCodeCLIBackend("opencode", workdir=".")
    backend.set_session_id_sink(sinking)

    result = await backend.execute(prompt="hola", model="m/n", session_id=None)

    assert result.stdout == "Hola\n"
    assert result.returncode == 1
    assert result.session_id == SID
