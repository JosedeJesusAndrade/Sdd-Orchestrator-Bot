"""Hermetic wrapper tests around ``scripts/engine_validation.py`` (task 5.2/5.4).

The harness script is executed in a clean child environment (no ``.env``, no
developer variables, isolated ``API_ENGINE_CAPACITY_PATH``). Exit codes follow
the script contract: 0 PASS, 1 DEGRADED, 2 SKIP. SKIP must not write a capacity
verdict or report; PASS/DEGRADED write only the isolated temp files. A CI
runner without OpenCode installed is expected to land on SKIP (exit 2).
"""

from __future__ import annotations

import json
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from tests.e2e import REAL_ENGINE_CAPACITY_PATH, capacity_snapshot
from tests.seam_support import PROJECT_ROOT, run_python

pytestmark = pytest.mark.e2e

_HARNESS_SCRIPT = PROJECT_ROOT / "scripts" / "engine_validation.py"
_EXIT_CODES = {0, 1, 2}


def _run_harness(
    capacity_path: Path, workdir: Path, *, gate: bool
) -> CompletedProcess[str]:
    env: dict[str, str | None] = {
        "API_ENGINE_CAPACITY_PATH": str(capacity_path),
        "OPENCODE_WORKDIR": str(workdir),
        "OPENCODE_PASSWORD": None,
        "OPENCODE_SERVER_PASSWORD": None,
    }
    env["RUN_ENGINE_HARNESS"] = "1" if gate else None
    runner = (
        "import runpy\n"
        f"runpy.run_path({str(_HARNESS_SCRIPT)!r}, run_name='__main__')\n"
    )
    return run_python(runner, env=env)


def test_harness_exit_codes_and_capacity_isolation(
    tmp_path: Path, e2e_capacity_path: Path
) -> None:
    assert e2e_capacity_path != REAL_ENGINE_CAPACITY_PATH
    real_before = capacity_snapshot(REAL_ENGINE_CAPACITY_PATH)
    capacity_path = tmp_path / "engine_capacity.json"
    report_path = tmp_path / "engine_validation_report.json"

    result = _run_harness(capacity_path, tmp_path, gate=True)

    assert result.returncode in _EXIT_CODES, (
        f"unexpected harness exit {result.returncode}: "
        f"stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    if result.returncode == 2:
        assert "SKIP:" in result.stdout
        assert "OPENCODE_PASSWORD" in result.stdout
        assert "No capacity verdict was written" in result.stdout
        assert not capacity_path.exists()
        assert not report_path.exists()
    else:
        expected_outcome = "PASS" if result.returncode == 0 else "DEGRADED"
        assert capacity_path.exists()
        assert report_path.exists()
        verdict = json.loads(capacity_path.read_text(encoding="utf-8"))
        report = json.loads(report_path.read_text(encoding="utf-8"))
        assert report["outcome"] == expected_outcome
        assert 1 <= verdict["supported_turns"] <= 8
    assert capacity_snapshot(REAL_ENGINE_CAPACITY_PATH) == real_before


def test_harness_without_gate_skips_without_writing(
    tmp_path: Path, e2e_capacity_path: Path
) -> None:
    assert e2e_capacity_path != REAL_ENGINE_CAPACITY_PATH
    real_before = capacity_snapshot(REAL_ENGINE_CAPACITY_PATH)
    capacity_path = tmp_path / "engine_capacity.json"
    report_path = tmp_path / "engine_validation_report.json"

    result = _run_harness(capacity_path, tmp_path, gate=False)

    assert result.returncode == 2
    assert "RUN_ENGINE_HARNESS is not enabled" in result.stdout
    assert not capacity_path.exists()
    assert not report_path.exists()
    assert capacity_snapshot(REAL_ENGINE_CAPACITY_PATH) == real_before
