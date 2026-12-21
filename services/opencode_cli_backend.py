"""OpenCode CLI backend — executes prompts via subprocess.

Phase 2 logging: every subprocess execution emits structured events:
  - INFO    event=subprocess_start     (cmd, model)
  - INFO    event=subprocess_complete  (cmd, model, returncode, duration_s)
  - WARNING event=subprocess_timeout   (cmd, timeout_s)
  - ERROR   event=subprocess_error     (cmd, model, returncode, stderr)
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import time
from collections.abc import Awaitable, Callable

from services.ai_backend import AIBackendResult
from services.opencode_v2.cli import extract_session_id, parse_run_output
from utils.logging import get_module_logger, log_exception

logger = get_module_logger(__name__)


def _extract_session_id(raw_stdout: str) -> str | None:
    """Best-effort ``ses_...`` id from arbitrary CLI output (drift fallback)."""
    return extract_session_id(raw_stdout)


def _parse_json_output(raw_stdout: str) -> tuple[str, str | None]:
    """Delegate to the pure v2 NDJSON parser (name kept for callers/tests)."""
    return parse_run_output(raw_stdout)


class OpenCodeCLIBackend:
    """Executes OpenCode prompts via CLI subprocess."""

    #: One-shot subprocess output cannot be streamed incrementally.
    supports_live_progress = False

    def __init__(self, opencode_cmd: str, workdir: str, timeout: int = 300):
        self._cmd = opencode_cmd
        self._workdir = workdir
        self._timeout = timeout
        self._current_process: asyncio.subprocess.Process | None = None
        self._session_id_sink: Callable[[str], Awaitable[None]] | None = None

    def set_session_id_sink(self, sink: Callable[[str], Awaitable[None]] | None) -> None:
        """Install a callback fired once the session id is known (end of turn)."""
        self._session_id_sink = sink

    async def _notify_session_created(self, sid: str) -> None:
        """Best-effort early report of the id; never breaks the turn."""
        if self._session_id_sink is None:
            return
        try:
            await self._session_id_sink(sid)
        except Exception:
            log_exception(
                "opencode_session_id_sink_failed",
                module=__name__,
                level=logging.WARNING,
                session_id=sid,
            )

    async def execute(
        self,
        prompt: str,
        model: str,
        session_id: str | None,
        agent: str | None = None,
        workdir: str | None = None,
        source_label: str = "",
        timeout: float | None = None,
        on_progress: Callable[[str], Awaitable[None]] | None = None,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
    ) -> AIBackendResult:
        """Execute a prompt via the OpenCode CLI subprocess.

        ``on_delta`` is accepted for AIBackend protocol compatibility and
        ignored: a one-shot subprocess cannot emit visible text increments
        (``supports_live_progress`` stays ``False``).

        Phase 2 logging: emits subprocess_start/complete/timeout/error events
        with structured fields. The `cmd` field is the OpenCode CLI name
        (not the full prompt) — prompts may contain user data we don't want
        in logs.

        Args:
            timeout: Per-call timeout in seconds (F10). Overrides the
                constructor's ``self._timeout``. ``None`` means "use the
                backend default". The effective value is the one used by
                ``asyncio.wait_for`` AND reported in the timeout event/error
                so the log is truthful about what actually happened.
        """
        effective_timeout = timeout if timeout is not None else self._timeout
        cmd_parts = [self._cmd, "run", "--format", "json"]
        if model:
            cmd_parts.extend(["--model", model])
        if agent:
            cmd_parts.extend(["--agent", agent])
        if session_id:
            cmd_parts.extend(["--continue", "--session", session_id])
        # Prepend frontend marker + fix Windows newline-as-separator bug.
        # The label is supplied by the frontend (ChatView.source_label) so the
        # execution engine carries no hardcoded frontend branding.
        effective_workdir = workdir or self._workdir
        labeled = f"[{source_label}] {prompt}" if source_label else prompt
        cmd_parts.append(labeled.replace("\n", " "))

        env = os.environ.copy()
        env["NO_COLOR"] = "1"

        logger.info(
            "Subprocess start",
            extra={
                "event": "subprocess_start",
                "cmd": self._cmd,
                "model": model,
                "workdir": effective_workdir,
            },
        )
        start_time = time.monotonic()

        proc = await asyncio.create_subprocess_exec(
            *cmd_parts,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=effective_workdir,
            env=env,
        )
        self._current_process = proc

        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(),
                timeout=effective_timeout,
            )
            elapsed = time.monotonic() - start_time
            returncode = proc.returncode or 0

            if returncode != 0:
                logger.error(
                    "Subprocess failed",
                    extra={
                        "event": "subprocess_error",
                        "cmd": self._cmd,
                        "model": model,
                        "returncode": returncode,
                        "duration_s": round(elapsed, 3),
                        "stderr": (stderr.decode("utf-8", errors="replace") if stderr else "")[
                            :500
                        ],
                    },
                )
            else:
                logger.info(
                    "Subprocess complete",
                    extra={
                        "event": "subprocess_complete",
                        "cmd": self._cmd,
                        "model": model,
                        "returncode": returncode,
                        "duration_s": round(elapsed, 3),
                    },
                )

            raw_stdout = stdout.decode("utf-8", errors="replace") if stdout else ""
            response_text, session_id = _parse_json_output(raw_stdout)
            if session_id is not None:
                await self._notify_session_created(session_id)

            return AIBackendResult(
                stdout=response_text,
                stderr=stderr.decode("utf-8", errors="replace") if stderr else "",
                returncode=returncode,
                session_id=session_id,
            )
        except TimeoutError:
            elapsed = time.monotonic() - start_time
            logger.warning(
                "Subprocess timeout",
                extra={
                    "event": "subprocess_timeout",
                    "cmd": self._cmd,
                    "model": model,
                    "timeout_s": effective_timeout,
                    "elapsed_s": round(elapsed, 3),
                },
            )
            self.cancel()
            return AIBackendResult(
                stderr=f"Timeout: el prompt tardó más de {effective_timeout}s.",
                returncode=-1,
                timed_out=True,
            )
        finally:
            self._current_process = None

    def cancel(self) -> None:
        if self._current_process is None:
            return
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(self._current_process.pid)],
                    capture_output=True,
                )
            else:
                self._current_process.terminate()
        except Exception:
            log_exception(
                "subprocess_kill_failed",
                module=__name__,
                level=logging.WARNING,
                pid=self._current_process.pid,
            )
