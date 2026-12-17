"""Self-tests for the shared subprocess seam helper (``tests/seam_support.py``).

Later core-isolation phases use ``probe_import`` to assert that the core never
drags ``telegram``/``flet``/``frontends`` into ``sys.modules``. These tests prove
the helper itself reports correctly on today's code.

After the config split (item 3a) the probe targets ``core_config`` — the
frontend-agnostic half — and the fail-fast is triggered explicitly via
``load_telegram_config`` rather than by importing a module.
"""

from __future__ import annotations

import pytest

from tests.seam_support import (
    BatchCase,
    ImportProbeCache,
    ProbeResult,
    loaded_modules,
    run_python,
    run_script_batch,
)

_PROBE_CASES: dict[str, tuple[str, ...]] = {
    "core_config": ("core_config",),
    "telegram": ("telegram",),
    "group": ("core_config", "formatting.markdown"),
}


@pytest.fixture(scope="module")
def seam_probes(import_probes: ImportProbeCache) -> dict[str, ProbeResult]:
    return import_probes.probe_batch(_PROBE_CASES)


def test_probe_reports_core_config_as_frontend_free(
    seam_probes: dict[str, ProbeResult],
) -> None:
    result = seam_probes["core_config"]
    assert result.returncode == 0, result.stderr
    assert loaded_modules(result) == set()


def test_probe_detects_telegram_when_it_is_imported(
    seam_probes: dict[str, ProbeResult],
) -> None:
    result = seam_probes["telegram"]
    assert result.returncode == 0, result.stderr
    assert "telegram" in loaded_modules(result)


def test_probe_batches_groups_and_watch_is_part_of_the_cache_key(
    seam_probes: dict[str, ProbeResult],
    import_probes: ImportProbeCache,
) -> None:
    group = seam_probes["group"]
    assert group.returncode == 0, group.stderr
    assert loaded_modules(group) == set()

    default = import_probes.probe("telegram")
    watched = import_probes.probe("telegram", watch=("flet",))
    assert default.returncode == 0, default.stderr
    assert "telegram" in loaded_modules(default)
    assert watched.returncode == 0, watched.stderr
    assert loaded_modules(watched) == set()


def test_run_python_injects_a_valid_allow_list_by_default() -> None:
    result = run_python("import telegram_config; print(len(telegram_config.ALLOWED_CHAT_IDS))")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "1"


def test_run_python_can_override_the_allow_list_to_trigger_failfast() -> None:
    script = "from telegram_config import load_telegram_config; load_telegram_config()"
    result = run_python(script, env={"ALLOWED_CHAT_IDS": ""})

    assert result.returncode == 1
    assert "ALLOWED_CHAT_IDS inválido" in result.stderr


def test_run_script_batch_reports_unexpected_exception_and_system_exit() -> None:
    results = run_script_batch(
        [
            BatchCase(id="exception", script="raise ValueError('boom')"),
            BatchCase(id="exit-int", script="import sys; sys.exit(3)"),
            BatchCase(id="exit-message", script="import sys; sys.exit('fatal')"),
        ]
    )
    failure = results["exception"]
    assert failure.returncode == 1
    assert failure.error == "ValueError: boom"
    assert "ValueError: boom" in failure.stderr
    assert failure.system_exit is None
    exit_int = results["exit-int"]
    assert exit_int.returncode == 3
    assert exit_int.system_exit == 3
    assert exit_int.error is None
    exit_message = results["exit-message"]
    assert exit_message.returncode == 1
    assert exit_message.system_exit == "fatal"
    assert exit_message.error is None
    assert "fatal" in exit_message.stderr
