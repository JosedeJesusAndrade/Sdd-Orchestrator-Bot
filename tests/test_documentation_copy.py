"""Documentation copy guards.

F1: the voseo check must use WORD-BOUNDARY matching. A naive substring search
counts legitimate words that merely contain a voseo term (``modales`` contains
``dale``) as false positives. With ``\\b`` boundaries the real check is clean:
zero voseo rioplatense, and the legit ``modales`` is never flagged.
"""

from __future__ import annotations

import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_DOCS = ("README.md", "DOCUMENTACION.md")
_API_DOCS = (
    "docs/api/contract.md",
    "docs/api/pairing.md",
    "docs/api/target-architecture.md",
    "docs/api/tls-reverse-proxy.md",
    "docs/flet-apk.md",
)
_APK_DOC = "docs/flet-apk.md"


def _read(relative_path: str) -> str:
    return (_REPO_ROOT / relative_path).read_text(encoding="utf-8")

# Only the unmistakably-voseo accented imperatives/forms (plus "dale", which the
# legacy naive grep flagged via "modales"). The accents avoid colliding with the
# legitimate third-person forms (``usa``, ``hace``, ``espera``, ...).
_VOSEO = re.compile(
    r"\b(?:"
    r"tenés|querés|podés|sabés|vení|andá|fijate|mirá|decime|usá|intentá|"
    r"escribí|hacé|poné|dejá|esperá|decile|tomá|elegí|abrí|cerrá|dale"
    r")\b",
    re.IGNORECASE,
)


def test_docs_have_zero_real_voseo() -> None:
    offenders: list[str] = []
    for name in _DOCS:
        text = (_REPO_ROOT / name).read_text(encoding="utf-8")
        for match in _VOSEO.finditer(text):
            line_no = text.count("\n", 0, match.start()) + 1
            offenders.append(f"{name}:{line_no}: {match.group(0)!r}")
    assert offenders == [], "Voseo rioplatense en la documentación: " + ", ".join(offenders)


def test_word_boundary_ignores_legit_word_containing_dale() -> None:
    # ``modales`` is a legitimate word, NOT voseo, even though it contains "dale".
    assert _VOSEO.search("muestra ft.AlertDialog modales, uno a la vez") is None
    # The naive substring (the old false positive) DOES match it; the boundary
    # regex is what makes the check trustworthy.
    assert re.search("dale", "modales") is not None
    assert re.search(r"\bdale\b", "modales") is None


def test_docs_describe_two_process_split_chat_tokens_and_extras() -> None:
    for name in _DOCS:
        text = _read(name)
        for needle in (
            "api_main.py",
            "telegram:{chat_id}",
            "provision_chat_token.py",
            "data/telegram_tokens.json",
            "HttpGateway",
            "HTTP/SSE",
        ):
            assert needle in text, f"{name} missing split/token guidance: {needle}"

    contract = _read("docs/api/contract.md")
    for needle in (
        "POST /v1/admin/chat-tokens",
        "telegram:{chat_id}",
        "POST /v1/transcriptions",
        "GET /v1/health/snapshot",
        "API_ENABLED",
    ):
        assert needle in contract, f"contract.md missing: {needle}"

    pairing = _read("docs/api/pairing.md")
    for needle in (
        "/v1/admin/chat-tokens",
        "telegram:{chat_id}",
        "data/telegram_tokens.json",
    ):
        assert needle in pairing, f"pairing.md missing: {needle}"

    target = _read("docs/api/target-architecture.md")
    for needle in ("P3 implementado", "api_main.py", "InProcessGateway", "HTTP/SSE"):
        assert needle in target, f"target-architecture.md missing: {needle}"

    tls = _read("docs/api/tls-reverse-proxy.md")
    for needle in ("api_main.py", "API_ENABLED"):
        assert needle in tls, f"tls-reverse-proxy.md missing: {needle}"


def test_docs_have_no_stale_in_process_or_embedded_api_claims() -> None:
    stale = (
        "API embebida",
        "no los ejecutes al mismo tiempo",
        "Telegram in-process",
        "bot arranca la API",
        "InProcessGateway(core",
        "InProcessGateway` llama al servicio en el mismo proceso",
        "1,830",
        "1,824",
        "≈1890",
    )
    # Only tracked docs are scanned. Personal gitignored docs (e.g. docs/GUIA-VISUAL.md)
    # are absent in clean checkouts/CI and must never be required here.
    candidate_docs = (*_DOCS, *_API_DOCS, "docs/governance.md")
    for name in candidate_docs:
        path = _REPO_ROOT / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for needle in stale:
            assert needle not in text, f"{name} still claims stale architecture: {needle}"


def test_flet_apk_doc_covers_preconditions_without_secrets() -> None:
    path = _REPO_ROOT / _APK_DOC
    assert path.is_file(), "docs/flet-apk.md missing"
    text = path.read_text(encoding="utf-8")
    for needle in (
        "flet build apk",
        "flet build aab",
        "build/flutter",
        "serious_python package",
        "--split-per-abi",
        "--android-signing-key-",
        "flet clean",
        "flet run --android",
        "FLET_APP_STORAGE_DATA",
        "FLET_APP_STORAGE_CACHE",
        "FLET_APP_STORAGE_TEMP",
        "API_BASE_URL",
        "127.0.0.1",
        "--base-url",
        "INTERNET",
        "usesCleartextTraffic",
        "/v1/pairing/exchange",
        "/v1/pairing/code",
        "flet_client.json",
        "Last-Event-ID",
        "client_msg_id",
        "keystore",
        "no se ejecuta en CI",
    ):
        assert needle in text, f"flet-apk.md missing: {needle}"

    assert _VOSEO.search(text) is None, "Voseo rioplatense en docs/flet-apk.md"
    assert not re.search(r"-----BEGIN [A-Z ]*PRIVATE KEY-----", text)
    assert not re.search(r"\d{8,10}:[A-Za-z0-9_-]{30,}", text)

    pyproject = _read("pyproject.toml")
    assert "usesCleartextTraffic" in pyproject
    active_lines = [
        line for line in pyproject.splitlines() if not line.lstrip().startswith("#")
    ]
    assert not any("usesCleartextTraffic" in line for line in active_lines)
