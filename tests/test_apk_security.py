"""Static security/release guards for the Android APK (P7, D11).

Hermetic and fast: parses ``pyproject.toml``, AST-scans the packaged client
Python sources for TLS verification bypasses, inspects tracked files with
``git ls-files`` and checks CI workflows. No Flutter/Android SDK required.
"""

from __future__ import annotations

import ast
import re
import subprocess
import tomllib
from pathlib import Path, PurePosixPath
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parent.parent
_PYPROJECT = _REPO_ROOT / "pyproject.toml"
_WORKFLOWS = _REPO_ROOT / ".github" / "workflows"

_CLIENT_CODE_ROOTS = (
    "main.py",
    "core_config.py",
    "gateway",
    "flet_app",
    "contracts",
    "services",
    "utils",
    "formatting",
    "locales",
)

_DANGEROUS_PERMISSIONS = (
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

_FORBIDDEN_ARCHIVE_SUFFIXES = (".jks", ".keystore", ".p12", ".apk", ".aab")
_FORBIDDEN_TRACKED_NAMES = {
    "sessions.json",
    "sessions.json.bak",
    "sessions.json.lock",
    "telegram_tokens.json",
}
_FORBIDDEN_TRACKED_PREFIXES = (
    "sessions.json.bak-",
    "bot.log",
    "flet_client",
    "telegram_tokens",
)
_EXAMPLE_FILES = {".env.example", "sessions.example.json"}
_PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
_TELEGRAM_TOKEN_RE = re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{30,}\b")
_TLS_KEYWORDS = {"verify", "verify_ssl", "ssl_verify"}


def _load_pyproject() -> dict[str, Any]:
    with _PYPROJECT.open("rb") as handle:
        return tomllib.load(handle)


def _active_pyproject_lines() -> list[str]:
    return [
        line
        for line in _PYPROJECT.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    ]


def _client_python_files() -> list[Path]:
    files: list[Path] = []
    for root in _CLIENT_CODE_ROOTS:
        path = _REPO_ROOT / root
        if path.is_file():
            files.append(path)
        elif path.is_dir():
            files.extend(sorted(path.rglob("*.py")))
    return files


def _tls_bypass_offenses() -> list[str]:
    offenses: list[str] = []
    for path in _client_python_files():
        relative = path.relative_to(_REPO_ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for keyword in node.keywords:
                    if (
                        keyword.arg in _TLS_KEYWORDS
                        and isinstance(keyword.value, ast.Constant)
                        and keyword.value.value is False
                    ):
                        offenses.append(f"{relative}: keyword {keyword.arg}=False")
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values, strict=True):
                    if (
                        isinstance(key, ast.Constant)
                        and key.value in _TLS_KEYWORDS
                        and isinstance(value, ast.Constant)
                        and value.value is False
                    ):
                        offenses.append(f"{relative}: dict {key.value}=False")
            if isinstance(node, ast.Attribute) and node.attr in {
                "_create_unverified_context",
                "CERT_NONE",
            }:
                offenses.append(f"{relative}: {node.attr}")
            if isinstance(node, ast.Name) and node.id == "CERT_NONE":
                offenses.append(f"{relative}: CERT_NONE")
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if (
                        isinstance(target, ast.Attribute)
                        and target.attr in {"verify", "verify_ssl", "check_hostname"}
                        and isinstance(node.value, ast.Constant)
                        and node.value.value is False
                    ):
                        offenses.append(f"{relative}: {target.attr} = False")
    return offenses


def test_no_dangerous_or_extra_android_permissions_declared() -> None:
    config = _load_pyproject()
    android = config["tool"]["flet"]["android"]
    assert "permission" not in android, "no [tool.flet.android.permission] extras"
    active_lines = _active_pyproject_lines()
    for token in _DANGEROUS_PERMISSIONS:
        assert not any(token in line for line in active_lines), (
            f"dangerous Android permission enabled in pyproject.toml: {token}"
        )
    assert "INTERNET" in _PYPROJECT.read_text(encoding="utf-8"), (
        "INTERNET default permission should be documented"
    )


def test_cleartext_blocked_and_allowbackup_false_configured() -> None:
    assert not any("usesCleartextTraffic" in line for line in _active_pyproject_lines()), (
        "usesCleartextTraffic must stay absent/commented"
    )
    config = _load_pyproject()
    manifest_app = config["tool"]["flet"]["android"]["manifest_application"]
    allow_backup = manifest_app["allowBackup"]
    assert isinstance(allow_backup, str), "allowBackup must be a string for Android"
    assert allow_backup == "false"


def test_client_code_has_no_tls_verification_bypass() -> None:
    assert _client_python_files(), "expected packaged client Python sources"
    offenses = _tls_bypass_offenses()
    assert offenses == [], "client code must use standard TLS verification:\n" + "\n".join(offenses)


def _tracked_files() -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=_REPO_ROOT,
        capture_output=True,
        check=True,
    )
    return [entry for entry in result.stdout.decode("utf-8").split("\0") if entry]


def test_no_keystores_secrets_or_env_files_tracked() -> None:
    tracked = _tracked_files()
    assert tracked, "git ls-files returned no tracked files"
    offenders: list[str] = []
    for raw in tracked:
        path = PurePosixPath(raw)
        name = path.name
        if path.suffix.lower() in _FORBIDDEN_ARCHIVE_SUFFIXES:
            offenders.append(f"artifact/keystore tracked: {raw}")
        if name in _FORBIDDEN_TRACKED_NAMES or name.startswith(_FORBIDDEN_TRACKED_PREFIXES):
            offenders.append(f"runtime state/secret file tracked: {raw}")
        if name == ".env" or (name.startswith(".env.") and name not in _EXAMPLE_FILES):
            offenders.append(f"env file tracked: {raw}")
        if raw.startswith("data/"):
            offenders.append(f"runtime data tracked: {raw}")
    assert offenders == [], "tracked secrets/keystores/data:\n" + "\n".join(offenders)

    content_offenders: list[str] = []
    for raw in tracked:
        try:
            text = (_REPO_ROOT / raw).read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if _PRIVATE_KEY_RE.search(text):
            content_offenders.append(f"private key material: {raw}")
        if _TELEGRAM_TOKEN_RE.search(text):
            content_offenders.append(f"telegram bot token pattern: {raw}")
    assert content_offenders == [], "secret material in tracked files:\n" + "\n".join(
        content_offenders
    )


def test_workflows_do_not_run_flet_or_flutter_builds() -> None:
    workflows = sorted(_WORKFLOWS.glob("*.yml")) + sorted(_WORKFLOWS.glob("*.yaml"))
    assert workflows, "expected CI workflow files"
    for workflow in workflows:
        lowered = workflow.read_text(encoding="utf-8").lower()
        for forbidden in ("flet build", "flutter build", "flet_cli"):
            assert forbidden not in lowered, f"{workflow.name} must not invoke {forbidden!r}"


def test_hygiene_files_are_excluded_from_apk_package() -> None:
    config = _load_pyproject()
    excludes = set(config["tool"]["flet"]["app"]["exclude"])
    required = (
        "sessions.example.json",
        "telegram_config.py",
        "SECURITY.md",
        "CONTRIBUTING.md",
        "CODE_OF_CONDUCT.md",
        "CHANGELOG.md",
        "NOTICE",
        ".env",
        ".env.local",
        ".env.example",
        "sessions.json",
        "sessions.json.bak",
        "sessions.json.lock",
        "bot.log",
        "data",
        "tests",
        "docs",
        "scripts",
        "examples",
        "pyproject.toml",
        "requirements.txt",
        "uv.lock",
    )
    missing = [name for name in required if name not in excludes]
    assert not missing, f"APK exclude missing hygiene entries: {missing}"
