"""Shared helpers for subprocess ``sys.modules`` seam and env-config tests.

Boundary probes assert that importing a core module never drags
``telegram``/``flet``/``frontends`` into ``sys.modules``, and env-config
probes assert process exit/unico semantics. Both need a fresh interpreter, but
spawning one per scenario is slow and leaks the developer environment.

This module owns the subprocess plumbing:

* :func:`clean_env` builds an allowlist-only environment (no ``.env``-derived
  or ``BOT_*``/``API_*``/``OPENCODE_*`` variables, no ``.env`` file loading).
* :func:`run_python` runs one script in a fresh clean interpreter.
* :func:`run_script_batch` runs many scenarios in a single child, applying each
  scenario's env overrides with module/env/logging restoration between cases.
* :func:`probe_import_batch` batches import-boundary probes in one child.
* :class:`ImportProbeCache` backs the session-scoped ``import_probes`` fixture.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

#: Modules the core must never import.
FRONTEND_MODULES: tuple[str, ...] = ("telegram", "flet", "frontends")

#: OS/interpreter variables needed to start Python and resolve the probe.
_ENV_ALLOWLIST: tuple[str, ...] = (
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "PATH",
    "TEMP",
    "TMP",
    "TMPDIR",
    "HOME",
    "USERPROFILE",
    "LOCALAPPDATA",
    "APPDATA",
    "PROGRAMDATA",
)

#: Probe children must ignore any developer ``.env`` file (product code calls
#: ``dotenv.load_dotenv`` at import time; ``override=False`` still leaks keys
#: the probe did not set explicitly). Turning it into a no-op keeps env probes
#: hermetic whether or not a ``.env`` exists in the working tree.
_HERMETIC_BOOTSTRAP = (
    "import dotenv as _seam_dotenv\n"
    "def _seam_no_load_dotenv(*args, **kwargs):\n"
    "    return False\n"
    "_seam_dotenv.load_dotenv = _seam_no_load_dotenv\n"
    "del _seam_dotenv, _seam_no_load_dotenv\n"
)

#: JSON-lines protocol runner executed once per batch child.
_BATCH_RUNNER = r"""
import contextlib
import io
import json
import logging
import os
import sys
import traceback

_PROJECT_ROOTS = {
    "api", "api_main", "bot", "contracts", "core_config", "telegram_config",
    "data", "examples", "flet_app", "formatting", "frontends",
    "gateway", "handlers", "locales", "opencode", "persistence",
    "scripts", "services", "tests", "utils",
}
_PURGE_ROOTS = _PROJECT_ROOTS | {"telegram", "flet"}

try:
    import dotenv as _dotenv
except Exception:
    _dotenv = None
if _dotenv is not None:
    def _no_load_dotenv(*args, **kwargs):
        return False
    _dotenv.load_dotenv = _no_load_dotenv
    del _dotenv, _no_load_dotenv


def _purge_modules():
    for name in list(sys.modules):
        if name.split(".", 1)[0] in _PURGE_ROOTS:
            sys.modules.pop(name, None)


def _snapshot_logging():
    root = logging.getLogger()
    snapshot = {"": (root.level, list(root.handlers), list(root.filters), root.propagate)}
    for name, logger in list(logging.root.manager.loggerDict.items()):
        if isinstance(logger, logging.Logger):
            snapshot[name] = (
                logger.level,
                list(logger.handlers),
                list(logger.filters),
                logger.propagate,
            )
    return snapshot


def _restore_logging(snapshot):
    root = logging.getLogger()
    live = [("", root)]
    for name, logger in list(logging.root.manager.loggerDict.items()):
        if isinstance(logger, logging.Logger):
            live.append((name, logger))
    for name, logger in live:
        kept = snapshot.get(name, (None, [], [], None))[1]
        for handler in list(logger.handlers):
            if handler not in kept:
                logger.removeHandler(handler)
                close = getattr(handler, "close", None)
                if callable(close):
                    with contextlib.suppress(Exception):
                        close()
        if name not in snapshot:
            logger.filters[:] = []
            logger.setLevel(logging.NOTSET)
            logger.propagate = True
    for name, (level, handlers, filters, propagate) in snapshot.items():
        target = root if name == "" else logging.root.manager.loggerDict.get(name)
        if not isinstance(target, logging.Logger):
            continue
        target.handlers[:] = handlers
        target.filters[:] = filters
        target.setLevel(level)
        target.propagate = propagate


def _normalize_system_exit(code):
    if code is None:
        return 0, 0
    if isinstance(code, int):
        return code, code
    message = str(code)
    sys.stderr.write(message + "\n")
    return 1, message


def _run_case(case):
    try:
        compiled = compile(case["script"], "<seam-probe:" + case["id"] + ">", "exec")
    except Exception as exc:
        return {
            "id": case["id"],
            "returncode": 1,
            "stdout": "",
            "stderr": traceback.format_exc(),
            "error": type(exc).__name__ + ": " + str(exc),
            "system_exit": None,
        }
    out = io.StringIO()
    err = io.StringIO()
    returncode = 0
    error = None
    system_exit = None
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            exec(compiled, {"__name__": "__main__"})
        except SystemExit as exc:
            returncode, system_exit = _normalize_system_exit(exc.code)
        except Exception as exc:
            returncode = 1
            error = type(exc).__name__ + ": " + str(exc)
            traceback.print_exc()
    return {
        "id": case["id"],
        "returncode": returncode,
        "stdout": out.getvalue(),
        "stderr": err.getvalue(),
        "error": error,
        "system_exit": system_exit,
    }


def main():
    cases = json.loads(sys.stdin.read())
    baseline_env = dict(os.environ)
    baseline_path = list(sys.path)
    logging_snapshot = _snapshot_logging()
    real_stdout = sys.stdout
    real_stderr = sys.stderr
    sys.stdin = io.StringIO("")
    for case in cases:
        _purge_modules()
        os.environ.clear()
        os.environ.update(baseline_env)
        for key, value in (case.get("env") or {}).items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        sys.path[:] = baseline_path
        _restore_logging(logging_snapshot)
        entry = _run_case(case)
        sys.stdout = real_stdout
        sys.stderr = real_stderr
        real_stdout.write(json.dumps(entry, ensure_ascii=False) + "\n")
        real_stdout.flush()


main()
"""


@dataclass(frozen=True)
class ProbeResult:
    """Outcome of one scenario run in a clean child process."""

    returncode: int
    stdout: str
    stderr: str
    error: str | None = None
    system_exit: int | str | None = None


@dataclass(frozen=True)
class BatchCase:
    """One script scenario to execute inside a shared batch child."""

    id: str
    script: str
    env: dict[str, str | None] = field(default_factory=dict)


def clean_env(overrides: Mapping[str, str | None] | None = None) -> dict[str, str]:
    """Return a hermetic environment built from an OS allowlist only.

    No variables from the developer shell beyond the interpreter allowlist are
    inherited: no ``BOT_*``, ``API_*``, ``OPENCODE_*``, ``TELEGRAM_*``,
    ``JWT_*``, ``MONGO_*`` or ``OPENAI_*``. ``None`` in ``overrides`` removes a
    key; any other value replaces it.
    """
    env: dict[str, str] = {}
    for name in _ENV_ALLOWLIST:
        value = os.environ.get(name)
        if value is not None:
            env[name] = value
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["ALLOWED_CHAT_IDS"] = "111"
    if overrides is not None:
        for key, value in overrides.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
    return env


def run_python(
    script: str,
    *,
    env: Mapping[str, str | None] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ``script`` in a fresh hermetic interpreter rooted at the project.

    ``ALLOWED_CHAT_IDS`` defaults to a valid value so importing ``config`` in
    the child does not fail-fast; callers can override it (for example to
    assert the fail-fast itself). The child ignores any ``.env`` file.
    ``None`` in ``env`` removes an allowlisted key.
    """
    merged = clean_env(env)
    return subprocess.run(
        [sys.executable, "-c", _HERMETIC_BOOTSTRAP + script],
        cwd=PROJECT_ROOT,
        env=merged,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def run_script_batch(cases: list[BatchCase]) -> dict[str, ProbeResult]:
    """Run all ``cases`` in one hermetic child, returning results by case id.

    Each scenario gets its env overrides applied on top of the clean baseline.
    Between scenarios the child purges project/frontend modules, restores the
    environment, ``sys.path`` and logging handler state so imports and config
    re-evaluate from scratch. ``SystemExit`` is captured per scenario (its code
    becomes ``returncode``/``system_exit``); unexpected exceptions populate
    ``error`` and a traceback in ``stderr``. JSON is emitted with real unicode.
    """
    if not cases:
        return {}
    ids = [case.id for case in cases]
    if len(set(ids)) != len(ids):
        raise ValueError("BatchCase ids must be unique")
    payload = [
        {"id": case.id, "script": case.script, "env": dict(case.env)}
        for case in cases
    ]
    completed = subprocess.run(
        [sys.executable, "-c", _BATCH_RUNNER],
        input=json.dumps(payload, ensure_ascii=False),
        cwd=PROJECT_ROOT,
        env=clean_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    parsed: dict[str, ProbeResult] = {}
    for line in completed.stdout.splitlines():
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            entry = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue
        case_id = entry.get("id")
        if not isinstance(case_id, str) or case_id not in ids or case_id in parsed:
            continue
        parsed[case_id] = ProbeResult(
            returncode=int(entry.get("returncode", 1)),
            stdout=str(entry.get("stdout", "")),
            stderr=str(entry.get("stderr", "")),
            error=entry.get("error"),
            system_exit=entry.get("system_exit"),
        )
    results: dict[str, ProbeResult] = {}
    for case in cases:
        result = parsed.get(case.id)
        if result is None:
            result = ProbeResult(
                returncode=completed.returncode,
                stdout="",
                stderr=completed.stderr,
                error=f"batch child exited before reporting scenario {case.id!r}",
            )
        results[case.id] = result
    return results


def _import_probe_script(
    modules: tuple[str, ...],
    *,
    watch: tuple[str, ...] = FRONTEND_MODULES,
) -> str:
    lines = ["import sys"]
    for module in modules:
        lines.append(f"import {module}")
    lines.append(f"hits = [m for m in {watch!r} if m in sys.modules]")
    lines.append("print(','.join(sorted(hits)))")
    return "\n".join(lines) + "\n"


def loaded_modules(result: ProbeResult) -> set[str]:
    """Parse the comma-joined module names reported by an import probe."""
    return {name for name in result.stdout.strip().split(",") if name}


def probe_import_batch(
    cases: Mapping[str, tuple[str, ...]],
    *,
    env: Mapping[str, str | None] | None = None,
    watch: Sequence[str] = FRONTEND_MODULES,
) -> dict[str, ProbeResult]:
    """Import each scenario's modules and report loaded watched modules.

    All scenarios run in one hermetic child with module purge between cases.
    Within one scenario the modules are imported sequentially WITHOUT purging
    between them, so a group of modules can be checked as one boundary proof
    (the reported set is the union of modules loaded by the whole group).
    Each ``ProbeResult.stdout`` contains the comma-joined modules from
    ``watch`` (default :data:`FRONTEND_MODULES`) found in ``sys.modules``
    (same contract as :func:`probe_import`).
    """
    watch_tuple = tuple(watch)
    case_env = dict(env) if env is not None else {}
    batch = [
        BatchCase(
            id=case_id,
            script=_import_probe_script(tuple(modules), watch=watch_tuple),
            env=case_env,
        )
        for case_id, modules in cases.items()
    ]
    return run_script_batch(batch)


def probe_import(module: str) -> tuple[int, set[str]]:
    """Import ``module`` in a subprocess; report frontend modules loaded.

    Returns ``(returncode, loaded)`` where ``loaded`` is the intersection of
    ``FRONTEND_MODULES`` with the child's ``sys.modules`` after the import.
    """
    script = (
        "import sys\n"
        f"import {module}\n"
        f"hits = [m for m in {FRONTEND_MODULES!r} if m in sys.modules]\n"
        "print(','.join(sorted(hits)))\n"
    )
    result = run_python(script)
    loaded = {name for name in result.stdout.strip().split(",") if name}
    return result.returncode, loaded


class ImportProbeCache:
    """Session-scoped cache for batched import-boundary probes.

    Keyed by ``(modules tuple, env overrides)``. Results are cached for the
    pytest session so repeated probes in different tests reuse the same batch
    outcome; import failures stay visible in the returned :class:`ProbeResult`.
    """

    def __init__(self) -> None:
        self._results: dict[
            tuple[
                tuple[str, ...],
                tuple[tuple[str, str | None], ...],
                tuple[str, ...],
            ],
            ProbeResult,
        ] = {}

    @staticmethod
    def _env_key(
        env: Mapping[str, str | None] | None,
    ) -> tuple[tuple[str, str | None], ...]:
        if not env:
            return ()
        return tuple(sorted(env.items()))

    @staticmethod
    def _case_id(modules: tuple[str, ...]) -> str:
        return "probe:" + ",".join(modules)

    def probe(
        self,
        modules: tuple[str, ...] | str,
        *,
        env: Mapping[str, str | None] | None = None,
        watch: Sequence[str] | None = None,
    ) -> ProbeResult:
        module_tuple = (modules,) if isinstance(modules, str) else tuple(modules)
        watch_tuple = FRONTEND_MODULES if watch is None else tuple(watch)
        key = (module_tuple, self._env_key(env), watch_tuple)
        cached = self._results.get(key)
        if cached is None:
            case_id = self._case_id(module_tuple)
            cached = probe_import_batch(
                {case_id: module_tuple},
                env=env,
                watch=watch_tuple,
            )[case_id]
            self._results[key] = cached
        return cached

    def probe_batch(
        self,
        cases: Mapping[str, tuple[str, ...]],
        *,
        env: Mapping[str, str | None] | None = None,
        watch: Sequence[str] | None = None,
    ) -> dict[str, ProbeResult]:
        watch_tuple = FRONTEND_MODULES if watch is None else tuple(watch)
        results: dict[str, ProbeResult] = {}
        pending: dict[str, tuple[str, ...]] = {}
        keys: dict[
            str,
            tuple[
                tuple[str, ...],
                tuple[tuple[str, str | None], ...],
                tuple[str, ...],
            ],
        ] = {}
        for case_id, modules in cases.items():
            module_tuple = tuple(modules)
            key = (module_tuple, self._env_key(env), watch_tuple)
            keys[case_id] = key
            cached = self._results.get(key)
            if cached is not None:
                results[case_id] = cached
            else:
                pending[case_id] = module_tuple
        if pending:
            fresh = probe_import_batch(pending, env=env, watch=watch_tuple)
            for case_id, result in fresh.items():
                self._results[keys[case_id]] = result
                results[case_id] = result
        return {case_id: results[case_id] for case_id in cases}
