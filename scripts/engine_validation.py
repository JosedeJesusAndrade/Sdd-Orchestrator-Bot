"""Server-only engine concurrency validation harness (P2.4 / R-ENGINE-01/02).

This is an OPT-IN developer/operator tool. It starts ONLY the OpenCode v2
server (``opencode serve``) — never the Telegram bot and never the Flet GUI —
then opens 1..N distinct sessions in the same workdir and sends each one a
prompt carrying a UNIQUE marker. It asserts that:

  1. every turn reaches a terminal state within an explicit timeout;
  2. each turn's final text contains ITS OWN marker and NONE of the others;
  3. all turns complete (no hang, no crossed text).

The harness talks to the v2 ``/api/*`` surface only: readiness is the
authenticated ``GET /api/info`` JSON probe with ``version >= 2`` (performed by
:class:`OpenCodeServerManager`), the Basic-auth password is the resolved
``core_config.OPENCODE_PASSWORD`` (``OPENCODE_PASSWORD`` preferred, legacy
``OPENCODE_SERVER_PASSWORD`` fallback), and existing sessions get their
model/agent configured on the session before ``POST /api/session/{id}/prompt``.
The password is never logged.

It also records time-to-first-token and, when ``psutil`` is installed, the
server's peak RSS / CPU time per level. The verdict is written to the capacity
artifact consumed by :mod:`services.engine_capacity`, so the app CAPS its
``max_concurrent_turns`` to what the engine actually sustained.

Outcomes:
  PASS     — every requested level passed; capacity verdict written.
  DEGRADED — the largest passing level is lower than requested; the effective
             limit is capped to it and ``event=engine_capacity_degraded`` is
             logged at boot. Never fake parallelism.
  SKIP     — the harness could not run here (no binary, no password, no healthy
             v2 server, or even a single turn failed). NOTHING is written, so
             the configured default (3) is preserved.

Run it explicitly::

    RUN_ENGINE_HARNESS=1 .venv\\Scripts\\python.exe scripts\\engine_validation.py

Environment knobs:
  ENGINE_HARNESS_MAX_N   max level to validate (default 3, capped at 8)
  ENGINE_HARNESS_TIMEOUT per-turn timeout in seconds (default 120)
  ENGINE_HARNESS_MODEL   model ref (default core_config.DEFAULT_MODEL)
  ENGINE_HARNESS_WORKDIR workdir for the sessions (default OPENCODE_WORKDIR)
  ENGINE_HARNESS_CANCEL  ``1`` also checks cancel-B-while-A/C-continue
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib.util
import json
import os
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Make the repository importable when this file is executed directly
# (``python scripts/engine_validation.py``): sys.path[0] would otherwise be
# ``scripts/`` and ``import core_config`` would fail.
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import core_config  # noqa: E402
from services.engine_capacity import resolve_capacity_path, write_engine_capacity  # noqa: E402
from services.opencode_server import (  # noqa: E402
    OpenCodeServerClient,
    OpenCodeServerError,
    OpenCodeServerManager,
    ServerConfig,
)
from services.opencode_server_backend import OpenCodeServerBackend  # noqa: E402

DEFAULT_MAX_N = 3
MIN_TIMEOUT = 30.0
RESOURCE_SAMPLE_INTERVAL = 0.25
EXIT_PASS = 0
EXIT_DEGRADED = 1
EXIT_SKIP = 2


class HarnessSkipError(Exception):
    """Raised when the harness cannot produce a trustworthy verdict."""


@dataclass(frozen=True)
class TurnOutcome:
    label: str
    marker: str
    session_id: str
    terminal: str
    text: str = ""
    error: str = ""
    first_token_s: float | None = None
    duration_s: float = 0.0


@dataclass(frozen=True)
class LevelOutcome:
    level: int
    turns: tuple[TurnOutcome, ...]
    peak_rss_bytes: int | None = None
    cpu_seconds: float | None = None

    @property
    def passed(self) -> bool:
        return not self.problems

    @property
    def problems(self) -> list[str]:
        return _level_problems(self.turns)


@dataclass
class CapacityReport:
    outcome: str
    requested: int
    supported: int
    degraded: bool
    model: str
    workdir: str
    host: str
    port: int
    levels: list[LevelOutcome] = field(default_factory=list)
    cancel_check: str = "skipped"
    skip_reason: str = ""
    started_at: str = ""


# ── Assertions ────────────────────────────────────────────────────────


def _level_problems(turns: tuple[TurnOutcome, ...]) -> list[str]:
    """Return human-readable assertion failures for one concurrency level."""
    problems: list[str] = []
    markers = {turn.label: turn.marker for turn in turns}
    for turn in turns:
        if turn.terminal != "completed":
            problems.append(
                f"{turn.label}: terminal={turn.terminal} ({turn.error or 'no error text'})"
            )
            continue
        if not turn.text.strip():
            problems.append(f"{turn.label}: empty final text")
            continue
        if turn.marker not in turn.text:
            problems.append(f"{turn.label}: own marker missing from its text")
        for other_label, other_marker in markers.items():
            if other_label != turn.label and other_marker in turn.text:
                problems.append(f"{turn.label}: crossed text from {other_label}")
    return problems


def _make_marker(label: str) -> str:
    return f"ENGINE-{label}-{uuid.uuid4().hex[:12].upper()}"


def _prompt_for(marker: str) -> str:
    return (
        "Reply with exactly this token and nothing else. "
        "Do not use tools, do not explain, do not add punctuation or quotes: "
        f"{marker}"
    )


# ── Resource sampling (psutil optional) ──────────────────────────────


def _load_psutil() -> Any | None:
    """Import psutil dynamically so mypy does not require the optional dep."""
    if importlib.util.find_spec("psutil") is None:
        return None
    try:
        return importlib.import_module("psutil")
    except Exception:  # pragma: no cover - defensive only
        return None


class _ResourceSampler:
    """Sample the server's RSS/CPU in the background while a level runs."""

    def __init__(self, pid: int | None, psutil: Any | None) -> None:
        self._pid = pid
        self._psutil = psutil
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.peak_rss_bytes: int | None = None
        self.cpu_seconds: float | None = None

    async def __aenter__(self) -> _ResourceSampler:
        if self._pid is not None and self._psutil is not None:
            self._task = asyncio.create_task(self._run())
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        self._stop.set()
        if self._task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self) -> None:
        psutil = self._psutil
        assert psutil is not None
        try:
            proc = psutil.Process(self._pid)
        except Exception:
            return
        baseline_cpu: float | None = None
        while not self._stop.is_set():
            try:
                rss = int(proc.memory_info().rss)
                self.peak_rss_bytes = max(self.peak_rss_bytes or 0, rss)
                cpu = float(sum(proc.cpu_times()[:2]))
                if baseline_cpu is None:
                    baseline_cpu = cpu
                self.cpu_seconds = cpu - baseline_cpu
            except Exception:
                return
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=RESOURCE_SAMPLE_INTERVAL)


# ── Turns and levels ─────────────────────────────────────────────────


async def _run_turn(
    client: OpenCodeServerClient,
    *,
    label: str,
    marker: str,
    session_id: str,
    model: str,
    workdir: str,
    timeout: float,
    cancel_event: asyncio.Event | None = None,
) -> TurnOutcome:
    started = time.monotonic()
    loop = asyncio.get_running_loop()
    first_token: float | None = None

    async def on_progress(_text: str) -> None:
        nonlocal first_token
        if first_token is None:
            first_token = loop.time() - started
        if cancel_event is not None:
            cancel_event.set()

    backend = OpenCodeServerBackend(client, timeout=timeout)
    task = asyncio.create_task(
        backend.execute(
            _prompt_for(marker),
            model,
            session_id,
            agent=None,
            workdir=workdir,
            on_progress=on_progress,
        )
    )
    terminal = "completed"
    error = ""
    text = ""
    try:
        result = await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
        text = result.stdout
        if result.cancelled:
            terminal = "cancelled"
        elif not text.strip():
            terminal = "error"
            error = result.stderr or "empty output"
    except TimeoutError:
        terminal = "timeout"
        error = f"turn did not terminate in {timeout:g}s"
        backend.cancel()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(task, timeout=5.0)
    except asyncio.CancelledError:
        backend.cancel()
        raise
    except Exception as exc:
        terminal = "error"
        error = f"{type(exc).__name__}: {exc}"
    return TurnOutcome(
        label=label,
        marker=marker,
        session_id=session_id,
        terminal=terminal,
        text=text,
        error=error,
        first_token_s=first_token,
        duration_s=time.monotonic() - started,
    )


async def _run_level(
    client: OpenCodeServerClient,
    *,
    level: int,
    model: str,
    workdir: str,
    timeout: float,
    pid: int | None,
    psutil: Any | None,
) -> LevelOutcome:
    labels = [chr(ord("A") + index) for index in range(level)]
    markers = {label: _make_marker(label) for label in labels}
    session_ids: list[str] = []
    for label in labels:
        sid = await client.create_session(
            title=f"engine harness {label} {uuid.uuid4().hex[:6]}",
            directory=workdir,
        )
        session_ids.append(sid)

    async with _ResourceSampler(pid, psutil) as sampler:
        turns = await asyncio.gather(
            *(
                _run_turn(
                    client,
                    label=label,
                    marker=markers[label],
                    session_id=session_ids[index],
                    model=model,
                    workdir=workdir,
                    timeout=timeout,
                )
                for index, label in enumerate(labels)
            )
        )
    return LevelOutcome(
        level=level,
        turns=tuple(turns),
        peak_rss_bytes=sampler.peak_rss_bytes,
        cpu_seconds=sampler.cpu_seconds,
    )


async def _cancel_check(
    client: OpenCodeServerClient,
    *,
    model: str,
    workdir: str,
    timeout: float,
) -> str:
    """Cancel B while A/C run; verify A/C still complete (optional T4.2).

    Returns a short status string. Inconclusive (e.g. the model finished too
    fast to cancel) is reported as such, never as a failure.
    """
    labels = ["A", "B", "C"]
    markers = {label: _make_marker(label) for label in labels}
    sessions: dict[str, str] = {}
    for label in labels:
        sessions[label] = await client.create_session(
            title=f"engine cancel {label} {uuid.uuid4().hex[:6]}",
            directory=workdir,
        )
    backends = {label: OpenCodeServerBackend(client, timeout=timeout) for label in labels}
    tasks = {
        label: asyncio.create_task(
            backends[label].execute(
                _prompt_for(markers[label]),
                model,
                sessions[label],
                agent=None,
                workdir=workdir,
            )
        )
        for label in labels
    }
    # Give all three time to actually start before cancelling B.
    await asyncio.sleep(max(2.0, min(timeout / 4, 10.0)))
    if tasks["B"].done():
        await asyncio.gather(*tasks.values(), return_exceptions=True)
        return "inconclusive (B finished before it could be cancelled)"
    backends["B"].cancel()
    b_cancelled = False
    try:
        b_result = await asyncio.wait_for(tasks["B"], timeout=15.0)
        b_cancelled = b_result.cancelled
    except Exception:
        b_cancelled = tasks["B"].cancelled()
    await asyncio.gather(tasks["A"], tasks["C"], return_exceptions=True)
    a_ok = (
        not tasks["A"].cancelled()
        and tasks["A"].exception() is None
        and bool(tasks["A"].result().stdout)
    )
    c_ok = (
        not tasks["C"].cancelled()
        and tasks["C"].exception() is None
        and bool(tasks["C"].result().stdout)
    )
    if a_ok and c_ok and b_cancelled:
        return "passed"
    if a_ok and c_ok:
        return "A/C continued (B cancellation inconclusive)"
    return "FAILED (A or C did not continue)"


# ── Orchestration ────────────────────────────────────────────────────


def _build_manager() -> OpenCodeServerManager:
    return OpenCodeServerManager(
        ServerConfig(
            host=core_config.OPENCODE_SERVER_HOST,
            port=core_config.OPENCODE_SERVER_PORT,
            password=core_config.OPENCODE_PASSWORD,
            binary=core_config.OPENCODE_SERVER_BINARY,
            directory=core_config.OPENCODE_WORKDIR,
            allow_remote=core_config.OPENCODE_SERVER_ALLOW_REMOTE,
        )
    )


def _default_max_n() -> int:
    raw = os.getenv("ENGINE_HARNESS_MAX_N", "").strip()
    try:
        parsed = int(raw) if raw else DEFAULT_MAX_N
    except ValueError:
        parsed = DEFAULT_MAX_N
    return max(1, min(8, parsed, core_config.API_MAX_CONCURRENT_TURNS))


def _timeout() -> float:
    raw = os.getenv("ENGINE_HARNESS_TIMEOUT", "").strip()
    try:
        parsed = float(raw) if raw else 120.0
    except ValueError:
        parsed = 120.0
    return max(MIN_TIMEOUT, parsed)


def _report_path() -> Path:
    return resolve_capacity_path(core_config.API_ENGINE_CAPACITY_PATH).with_name(
        "engine_validation_report.json"
    )


def _write_report(report: CapacityReport) -> Path:
    path = _report_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "outcome": report.outcome,
        "requested": report.requested,
        "supported": report.supported,
        "degraded": report.degraded,
        "model": report.model,
        "workdir": report.workdir,
        "host": report.host,
        "port": report.port,
        "started_at": report.started_at,
        "cancel_check": report.cancel_check,
        "skip_reason": report.skip_reason,
        "levels": [
            {
                "level": level.level,
                "passed": level.passed,
                "problems": level.problems,
                "peak_rss_bytes": level.peak_rss_bytes,
                "cpu_seconds": level.cpu_seconds,
                "turns": [
                    {
                        "label": turn.label,
                        "session_id": turn.session_id,
                        "terminal": turn.terminal,
                        "text": turn.text[:500],
                        "error": turn.error,
                        "first_token_s": turn.first_token_s,
                        "duration_s": round(turn.duration_s, 3),
                    }
                    for turn in level.turns
                ],
            }
            for level in report.levels
        ],
    }
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _print_level(level: LevelOutcome) -> None:
    print(f"  N={level.level}: {'PASS' if level.passed else 'FAIL'}")
    for turn in level.turns:
        first = "?" if turn.first_token_s is None else f"{turn.first_token_s:.2f}s"
        print(
            f"    {turn.label}: terminal={turn.terminal} first_token={first} "
            f"duration={turn.duration_s:.2f}s text={turn.text[:60]!r}"
        )
        if turn.error:
            print(f"    {turn.label}: error={turn.error}")
    if level.peak_rss_bytes is not None:
        rss = f"{level.peak_rss_bytes / (1024 * 1024):.1f} MiB"
        cpu = "n/a" if level.cpu_seconds is None else f"{level.cpu_seconds:.2f}s"
        print(f"    peak_rss={rss} cpu={cpu}")
    else:
        print("    peak_rss=n/a (psutil unavailable or server not owned)")
    for problem in level.problems:
        print(f"    problem: {problem}")


async def run_harness() -> CapacityReport:
    if os.getenv("RUN_ENGINE_HARNESS", "").strip() not in {"1", "true", "yes", "on"}:
        raise HarnessSkipError("RUN_ENGINE_HARNESS is not enabled")

    workdir = os.getenv("ENGINE_HARNESS_WORKDIR", core_config.OPENCODE_WORKDIR).strip()
    if not Path(workdir).is_dir():
        raise HarnessSkipError(f"workdir does not exist: {workdir}")
    if not core_config.OPENCODE_PASSWORD:
        raise HarnessSkipError(
            "OPENCODE_PASSWORD is not set (legacy fallback OPENCODE_SERVER_PASSWORD is also unset)"
        )

    model = os.getenv("ENGINE_HARNESS_MODEL", core_config.DEFAULT_MODEL).strip()
    timeout = _timeout()
    requested = _default_max_n()
    started_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    psutil = _load_psutil()
    manager = _build_manager()
    client = OpenCodeServerClient(manager.base_url, core_config.OPENCODE_PASSWORD, workdir)

    report = CapacityReport(
        outcome="SKIP",
        requested=requested,
        supported=0,
        degraded=False,
        model=model,
        workdir=workdir,
        host=core_config.OPENCODE_SERVER_HOST,
        port=core_config.OPENCODE_SERVER_PORT,
        started_at=started_at,
    )

    try:
        print(f"Starting OpenCode server at {manager.base_url} (workdir={workdir})")
        await manager.ensure_running(directory=workdir)
        pid = manager.pid
        print(f"Server healthy (pid={pid}, model={model}, timeout={timeout:g}s)")

        supported = 0
        for level in range(1, requested + 1):
            outcome = await _run_level(
                client,
                level=level,
                model=model,
                workdir=workdir,
                timeout=timeout,
                pid=pid,
                psutil=psutil,
            )
            report.levels.append(outcome)
            _print_level(outcome)
            if outcome.passed:
                supported = level
                continue
            if level == 1:
                # The engine cannot complete even ONE turn here: that is an
                # environment problem, not a parallelism verdict. SKIP and do
                # NOT lower the configured limit.
                raise HarnessSkipError(
                    "single-turn check failed: " + "; ".join(outcome.problems[:3])
                )
            break

        report.supported = supported
        report.degraded = supported < requested
        report.outcome = "DEGRADED" if report.degraded else "PASS"

        if os.getenv("ENGINE_HARNESS_CANCEL", "").strip() in {"1", "true", "yes", "on"}:
            if requested >= 3 and supported >= 3:
                report.cancel_check = await _cancel_check(
                    client, model=model, workdir=workdir, timeout=timeout
                )
            else:
                report.cancel_check = "skipped (needs a passing N=3 level)"
    finally:
        with contextlib.suppress(OpenCodeServerError):
            await manager.stop()
        await client.close()

    if report.outcome == "SKIP":
        return report

    write_engine_capacity(
        core_config.API_ENGINE_CAPACITY_PATH,
        report.supported,
        source="engine_validation",
        validated_at=started_at,
        degraded=report.degraded,
    )
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--report",
        action="store_true",
        help="Deprecated no-op; a JSON report is always written.",
    )
    parser.parse_args(argv)

    try:
        report = asyncio.run(run_harness())
    except HarnessSkipError as exc:
        print(f"SKIP: {exc}")
        print(
            "No capacity verdict was written. The configured concurrency limit "
            f"({core_config.API_MAX_CONCURRENT_TURNS}) is preserved."
        )
        return EXIT_SKIP
    except (OpenCodeServerError, OSError) as exc:
        print(f"SKIP: cannot start/probe the OpenCode server: {type(exc).__name__}: {exc}")
        return EXIT_SKIP

    path = _write_report(report)
    print(f"Report: {path}")
    if report.outcome == "PASS":
        print(f"PASS: engine sustains N={report.supported} (requested {report.requested})")
        return EXIT_PASS
    print(
        f"DEGRADED: engine sustains only N={report.supported} of {report.requested}; "
        "effective limit capped (event=engine_capacity_degraded at boot)."
    )
    return EXIT_DEGRADED


if __name__ == "__main__":
    raise SystemExit(main())
