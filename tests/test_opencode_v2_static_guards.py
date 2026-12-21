"""Static anti-v1 guards for the OpenCode v2 migration.

Production code must speak only the v2 ``/api/*`` surface (Basic user
``opencode``, resolved ``OPENCODE_PASSWORD``, direct read-only SQLite). Tests
and fixtures are excluded from the production scan because they intentionally
keep legacy tolerance fixtures (for example the legacy session-list parser and
``_messages_from_server`` shape) and the ``apksigner --verbose`` docs are
unrelated to OpenCode. The docs scan allows the documented legacy
``OPENCODE_SERVER_PASSWORD`` fallback but rejects removed v1 instructions and
the removed username env variable.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_PRODUCTION_ROOTS = ("services", "opencode", "persistence")
_PRODUCTION_EXTRA_FILES = ("core_config.py", "scripts/engine_validation.py")
_DOC_FILES = ("README.md", "DOCUMENTACION.md", ".env.example")
_API_DOC_DIR = "docs/api"

_FORBIDDEN_PRODUCTION: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("v1 health endpoint", re.compile(r"/global/health")),
    ("v1 async prompt endpoint", re.compile(r"prompt_async")),
    ("v1 config providers endpoint", re.compile(r"/config/providers")),
    ("v1 session status endpoint", re.compile(r"/session/status")),
    ("v1 directory query", re.compile(r"\?directory=")),
    (
        "v1 session/event/permission/abort route",
        re.compile(
            r"(?<!api)/session/|[\"']/session[\"']|(?:[\"']|POST |GET )/permission|"
            r"(?<!api)/abort\b|[\"']/event\b"
        ),
    ),
    ("removed db CLI command", re.compile(r"\bopencode\s+db\b")),
    ("removed verbose models flag", re.compile(r"--verbose")),
    ("removed username env", re.compile(r"OPENCODE_SERVER_USERNAME")),
    (
        "v1 SSE event name",
        re.compile(
            r"\b(?:message\.updated|message\.part\.updated|part\.delta|part\.updated|"
            r"session\.status|session\.error)\b"
        ),
    ),
)

_FORBIDDEN_DOCS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("v1 health endpoint", re.compile(r"/global/health")),
    ("v1 async prompt endpoint", re.compile(r"prompt_async")),
    ("v1 config providers endpoint", re.compile(r"/config/providers")),
    ("v1 session status endpoint", re.compile(r"/session/status")),
    ("v1 directory query", re.compile(r"\?directory=")),
    ("removed db CLI command", re.compile(r"\bopencode\s+db\b")),
    ("removed verbose models command", re.compile(r"models[^\n]*--verbose")),
    ("removed username env", re.compile(r"OPENCODE_SERVER_USERNAME")),
    ("v1 create session route", re.compile(r"\bPOST\s+/session\b")),
    ("v1 permission reply route", re.compile(r"\bPOST\s+/permission/")),
    ("v1 history route", re.compile(r"(?<!api)(?<!v1)/session/")),
)


def _production_files() -> list[Path]:
    files: list[Path] = []
    for root_name in _PRODUCTION_ROOTS:
        files.extend((PROJECT_ROOT / root_name).rglob("*.py"))
    for extra in _PRODUCTION_EXTRA_FILES:
        files.append(PROJECT_ROOT / extra)
    return sorted(files)


def _doc_files() -> list[Path]:
    files = [PROJECT_ROOT / name for name in _DOC_FILES]
    files.extend(sorted((PROJECT_ROOT / _API_DOC_DIR).glob("*.md")))
    return files


def _relative(path: Path) -> str:
    return path.relative_to(PROJECT_ROOT).as_posix()


_TEMPLATE_PLACEHOLDER = re.compile(r"\{[^{}]*\}")
_FSTRING_PREFIX = re.compile(r"(?<!\w)[fF](?=[\"'])")


def _normalize_template_line(line: str) -> str:
    """Best-effort normalization of f-string/template forms for static scanning.

    Strips ``f`` prefixes and placeholder braces so routes built as
    ``f"{base}/permission/{pid}/reply"`` collapse to a literal-looking path
    that the forbidden route patterns can inspect.
    """
    stripped = _TEMPLATE_PLACEHOLDER.sub("", line)
    return _FSTRING_PREFIX.sub("", stripped)


def _scan_text(
    text: str,
    patterns: tuple[tuple[str, re.Pattern[str]], ...],
    source: str,
) -> list[str]:
    offenders: list[str] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        normalized = _normalize_template_line(line)
        for label, pattern in patterns:
            if pattern.search(line) or pattern.search(normalized):
                offenders.append(f"{source}:{line_no}: {label}: {line.strip()}")
    return offenders


def _scan_lines(files: list[Path], patterns: tuple[tuple[str, re.Pattern[str]], ...]) -> list[str]:
    offenders: list[str] = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        offenders.extend(_scan_text(text, patterns, _relative(path)))
    return offenders


def test_production_has_no_v1_wire_literals_or_event_names() -> None:
    offenders = _scan_lines(_production_files(), _FORBIDDEN_PRODUCTION)
    assert offenders == [], "v1 assumptions in production:\n" + "\n".join(offenders)


def test_production_contains_no_db_command_argv() -> None:
    offenders: list[str] = []
    for path in _production_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and node.value == "db"
            ):
                offenders.append(f"{_relative(path)}:{getattr(node, 'lineno', 0)}: 'db' literal")
    assert offenders == [], "removed db CLI argv/literal in production:\n" + "\n".join(offenders)


def test_production_has_v2_endpoints_basic_auth_and_resolved_password() -> None:
    by_name = {_relative(path): path.read_text(encoding="utf-8") for path in _production_files()}
    required = {
        "services/opencode_server/client.py": (
            "/api/info",
            "/api/event",
            "/api/session",
            "/api/session/active",
            "/api/provider",
            "/api/model",
            "/api/permission/request",
            'AUTH_USERNAME = "opencode"',
            "httpx.BasicAuth(AUTH_USERNAME",
        ),
        "services/opencode_server/manager.py": ("/api/info", "OPENCODE_PASSWORD"),
        "services/opencode_v2/server_info.py": ("/api/info",),
        "services/opencode_v2/db.py": ("session_v2", "session_message", "session_part"),
        "core_config.py": ("OPENCODE_PASSWORD = resolve_opencode_password()",),
        "scripts/engine_validation.py": (
            "core_config.OPENCODE_PASSWORD",
            "/api/info",
        ),
        "opencode/db.py": ("mode=ro", "read_sql_sync"),
        "persistence/sessions.py": ('"session", "list", "--format", "json"',),
    }
    missing: list[str] = []
    for relative, needles in required.items():
        text = by_name.get(relative, "")
        for needle in needles:
            if needle not in text:
                missing.append(f"{relative}: missing {needle!r}")
    assert missing == [], "missing v2 markers:\n" + "\n".join(missing)

    harness = by_name["scripts/engine_validation.py"]
    assert "core_config.OPENCODE_SERVER_PASSWORD" not in harness
    client = by_name["services/opencode_server/client.py"]
    assert "BasicAuth(AUTH_USERNAME" in client


def test_send_prompt_body_is_text_only() -> None:
    path = PROJECT_ROOT / "services" / "opencode_server" / "client.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    send_prompt = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "send_prompt"
    )
    json_keys: list[list[str]] = []
    for node in ast.walk(send_prompt):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_request"
        ):
            continue
        for keyword in node.keywords:
            if keyword.arg != "json" or not isinstance(keyword.value, ast.Dict):
                continue
            json_keys.append(
                [
                    key.value
                    for key in keyword.value.keys
                    if isinstance(key, ast.Constant) and isinstance(key.value, str)
                ]
            )
    assert json_keys == [["text"]]


def test_docs_have_no_v1_commands_or_removed_username_env() -> None:
    offenders = _scan_lines(_doc_files(), _FORBIDDEN_DOCS)
    assert offenders == [], "v1 instructions in docs:\n" + "\n".join(offenders)

    docs_text = "\n".join(path.read_text(encoding="utf-8") for path in _doc_files())
    assert "OPENCODE_PASSWORD" in docs_text
    assert "OPENCODE_SERVER_PASSWORD" in docs_text


def test_static_guard_scanner_catches_literal_and_template_v1_forms() -> None:
    forbidden_snippets = [
        'url = "/global/health"',
        'url = "/config/providers"',
        'endpoint = "prompt_async"',
        'url = "/session/status"',
        'url = f"/session/{sid}/abort"',
        'url = "/session/ses_1/abort"',
        'url = f"/session/{sid}/message"',
        'url = "/permission"',
        'url = "POST /permission"',
        'url = f"/permission/{pid}/reply"',
        'url = f"{base}/permission/{pid}/reply"',
        'url = "/event"',
        'url = f"/event?directory={d}"',
        'url = f"{base}/event?since={since}"',
        'url = f"/api/session?directory={d}"',
        'username = os.environ["OPENCODE_SERVER_USERNAME"]',
        'command = "opencode db query"',
        'argv = ["opencode", "models", "--verbose"]',
        'event = "message.part.delta"',
        'event = "message.updated"',
        'event = "session.status"',
        'event = "session.error"',
    ]
    for snippet in forbidden_snippets:
        offenders = _scan_text(snippet, _FORBIDDEN_PRODUCTION, "<snippet>")
        assert offenders, f"guard missed forbidden v1 snippet: {snippet!r}"

    allowed_production_snippets = [
        'url = "/api/info"',
        'url = "/api/event"',
        'url = "/api/session/active"',
        'url = "/api/provider"',
        'url = "/api/permission/request"',
        'url = f"/api/session/{sid}"',
        'url = f"/api/session/{sid}/message"',
        'url = f"/api/session/{sid}/permission/{pid}/reply"',
        'url = f"/api/session/{sid}/prompt"',
    ]
    for snippet in allowed_production_snippets:
        offenders = _scan_text(snippet, _FORBIDDEN_PRODUCTION, "<snippet>")
        assert offenders == [], f"guard false positive for v2 snippet: {snippet!r}"

    allowed_docs_snippets = [
        "apksigner verify --verbose <apk>",
        "OPENCODE_SERVER_PASSWORD=secret  # documented legacy fallback",
    ]
    for snippet in allowed_docs_snippets:
        offenders = _scan_text(snippet, _FORBIDDEN_DOCS, "<docs>")
        assert offenders == [], f"docs guard false positive: {snippet!r}"

    forbidden_docs_snippets = [
        "OPENCODE_SERVER_USERNAME=opencode",
        "POST /session",
        "POST /permission/ses_1/reply",
        "opencode db query",
        "opencode models --verbose",
        "curl http://localhost:4096/session/status",
    ]
    for snippet in forbidden_docs_snippets:
        offenders = _scan_text(snippet, _FORBIDDEN_DOCS, "<docs>")
        assert offenders, f"docs guard missed forbidden v1 snippet: {snippet!r}"
