"""Static guards for Flet 1.0.3 APK build configuration (P1, D1/D2/D13).

Hermetic and fast: parses ``pyproject.toml``/``.gitignore``/source files and
simulates Flet's packaging rules without importing ``flet_cli`` or requiring
Flutter/Android SDK.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parent.parent
_PYPROJECT = _REPO_ROOT / "pyproject.toml"
_GITIGNORE = _REPO_ROOT / ".gitignore"
_ROOT_MAIN = _REPO_ROOT / "main.py"
_WORKFLOWS = _REPO_ROOT / ".github" / "workflows"

_EXPECTED_EXCLUDES = [
    "api",
    "api_main.py",
    "bot.py",
    "telegram_config.py",
    "frontends",
    "handlers",
    "opencode",
    "persistence",
    "data",
    "tmp",
    "tests",
    "docs",
    "examples",
    "scripts",
    "requirements.txt",
    "uv.lock",
    "sdd_orchestrator_telegram_bot.egg-info",
    "pyproject.toml",
    "README.md",
    "DOCUMENTACION.md",
    "SECURITY.md",
    "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md",
    "CHANGELOG.md",
    "NOTICE",
    "launcher.bat",
    "run_bot.bat",
    "run_workshop.bat",
    ".env",
    ".env.local",
    ".env.example",
    "sessions.json",
    "sessions.json.bak",
    "sessions.json.lock",
    "sessions.example.json",
    "bot.log",
    "bot.log.1",
    "bot.log.2",
    "bot.log.3",
]

_REQUIRED_CLIENT_ROOTS = {
    "main.py",
    "flet_app",
    "gateway",
    "contracts",
    "services",
    "core_config.py",
    "utils",
    "locales",
    "formatting",
}

# Deny-by-default allowlist: client code roots + the license file. Telegram
# helper scripts and the example sessions file are excluded from the APK for
# package hygiene (P7); any new packaged top-level entry must be reviewed.
_ALLOWED_PACKAGED = _REQUIRED_CLIENT_ROOTS | {"LICENSE"}

_FORBIDDEN_NAMES = {
    "data",
    "tests",
    "docs",
    "examples",
    "scripts",
    "requirements.txt",
    "uv.lock",
    "pyproject.toml",
    "sessions.json",
    "sessions.example.json",
    "telegram_config.py",
    "SECURITY.md",
    "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md",
    "CHANGELOG.md",
    "NOTICE",
}
_FORBIDDEN_PREFIXES = (".env", "sessions.json.", "bot.log")
_FORBIDDEN_SUFFIXES = (".egg-info",)


def _load_pyproject() -> dict[str, Any]:
    with _PYPROJECT.open("rb") as handle:
        return tomllib.load(handle)


def _is_forbidden(name: str) -> bool:
    if name in _FORBIDDEN_NAMES:
        return True
    if name.startswith(_FORBIDDEN_PREFIXES):
        return True
    return name.endswith(_FORBIDDEN_SUFFIXES)


def _packaged_top_level() -> set[str]:
    """Would-be packaged top-level entries per Flet 1.0.3 defaults + excludes."""
    config = _load_pyproject()
    excludes = set(config["tool"]["flet"]["app"]["exclude"])
    packaged: set[str] = set()
    for entry in _REPO_ROOT.iterdir():
        name = entry.name
        # Flet default excludes: hidden root entries, venvs, __pycache__/build.
        if name.startswith("."):
            continue
        if name in {"__pycache__", "build"}:
            continue
        if entry.is_dir() and (entry / "pyvenv.cfg").exists():
            continue
        if name in excludes:
            continue
        # Known residual local-only artifacts not representable without globs
        # (design risk #2): dynamic rotations/backups ignored by git.
        if name.startswith(("sessions.json.bak-", "bot.log.archive-")):
            continue
        packaged.add(name)
    return packaged


def test_root_main_shim_delegates_to_flet_app() -> None:
    assert _ROOT_MAIN.is_file(), "root main.py entry shim is missing"
    text = _ROOT_MAIN.read_text(encoding="utf-8")
    for needle in (
        "import flet as ft",
        "from flet_app.main import main",
        'if __name__ == "__main__":',
        "ft.run(main)",
    ):
        assert needle in text, f"main.py missing: {needle}"
    assert (_REPO_ROOT / "flet_app" / "main.py").is_file()


def test_tool_flet_identity_and_version_source() -> None:
    config = _load_pyproject()
    tool_flet = config["tool"]["flet"]
    assert tool_flet["org"] == "com.sddorchestrator"
    assert tool_flet["product"] == "SDD Orchestrator"
    assert tool_flet["bundle_id"] == "com.sddorchestrator.app"
    assert tool_flet["artifact"] == "sdd-orchestrator"
    assert tool_flet["build_number"] == 1
    assert config["project"]["version"] == "0.1.0"
    assert "build_version" not in tool_flet, "version must come from project.version"


def test_android_build_config_deps_split_jni_and_allowbackup() -> None:
    config = _load_pyproject()
    android = config["tool"]["flet"]["android"]
    assert android["dependencies"] == ["flet==1.0.3"]
    assert android["split_per_abi"] is True
    allow_backup = android["manifest_application"]["allowBackup"]
    assert isinstance(allow_backup, str), "allowBackup must be a string for Android"
    assert allow_backup == "false"
    overrides = config["tool"]["flet"]["flutter"]["pubspec"]["dependency_overrides"]
    assert overrides["jni"] == "^1.3.0"


_DANGEROUS_PERMISSION_TOKENS = (
    "RECORD_AUDIO",
    "CAMERA",
    "ACCESS_FINE_LOCATION",
    "ACCESS_COARSE_LOCATION",
    "ACCESS_BACKGROUND_LOCATION",
    "READ_EXTERNAL_STORAGE",
    "WRITE_EXTERNAL_STORAGE",
    "READ_MEDIA_IMAGES",
    "READ_MEDIA_VIDEO",
    "READ_MEDIA_AUDIO",
    "MANAGE_EXTERNAL_STORAGE",
)


def test_cleartext_and_permissions_are_not_enabled() -> None:
    text = _PYPROJECT.read_text(encoding="utf-8")
    active_lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    assert not any("usesCleartextTraffic" in line for line in active_lines)
    for token in _DANGEROUS_PERMISSION_TOKENS:
        assert not any(token in line for line in active_lines), (
            f"dangerous permission enabled in pyproject.toml: {token}"
        )
    config = _load_pyproject()
    android = config["tool"]["flet"]["android"]
    assert "permission" not in android, "no [tool.flet.android.permission] extras"
    manifest_app = android["manifest_application"]
    assert manifest_app.get("allowBackup") == "false"


def test_flet_exclude_list_is_exact_and_glob_free() -> None:
    config = _load_pyproject()
    excludes = config["tool"]["flet"]["app"]["exclude"]
    assert excludes == _EXPECTED_EXCLUDES
    for entry in excludes:
        assert not any(char in entry for char in "*?[]"), (
            f"exclude entry must be an exact path without globs: {entry!r}"
        )
        assert not Path(entry).is_absolute()


def test_gitignore_covers_build_artifacts_and_keystores() -> None:
    lines = {line.strip() for line in _GITIGNORE.read_text(encoding="utf-8").splitlines()}
    for pattern in ("build/", ".flet/", "*.apk", "*.aab", "*.jks", "*.keystore", "*.p12"):
        assert pattern in lines, f".gitignore missing: {pattern}"


def test_project_metadata_and_extras_are_apk_first() -> None:
    config = _load_pyproject()
    project = config["project"]
    assert "APK-first" in project["description"]
    assert "Telegram" in project["description"]
    keywords = project.get("keywords", [])
    assert "apk" in keywords and "flet" in keywords
    extras = project["optional-dependencies"]
    assert "flet==1.0.3" in extras["gui"]
    assert "flet[cli,desktop,web]==1.0.3" in extras["workshop"]
    assert "main" in config["tool"]["setuptools"]["py-modules"]
    assert "contracts" in config["tool"]["setuptools"]["packages"]


def test_workflows_do_not_run_flet_build() -> None:
    workflows = sorted(_WORKFLOWS.glob("*.yml"))
    assert workflows, "expected CI workflow files"
    for workflow in workflows:
        text = workflow.read_text(encoding="utf-8")
        assert "flet build" not in text, f"{workflow.name} must not run flet build"


def test_package_simulation_stays_within_client_allowlist() -> None:
    packaged = _packaged_top_level()
    missing = _REQUIRED_CLIENT_ROOTS - packaged
    assert not missing, f"required client roots would not be packaged: {sorted(missing)}"
    unexpected = packaged - _ALLOWED_PACKAGED
    assert not unexpected, (
        f"unexpected top-level entries would be packaged (review excludes): {sorted(unexpected)}"
    )


def test_package_simulation_excludes_sensitive_paths() -> None:
    packaged = _packaged_top_level()
    leaked = sorted(name for name in packaged if _is_forbidden(name))
    assert not leaked, f"sensitive top-level entries would be packaged: {leaked}"
