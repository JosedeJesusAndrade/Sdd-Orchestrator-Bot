"""Pure classification of the OpenCode v2 ``GET /api/info`` health probe.

The v2 server answers JSON ``ServerInfo`` only for an authenticated request.
A v1 server (or a proxy) may answer ``200`` with HTML, a wrong password gives
``401`` and an outdated binary can report a ``version`` < 2. Readiness must
only ever accept JSON with a parseable version whose major is at least 2.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Literal

ProbeReason = Literal[
    "ok",
    "unreachable",
    "unauthorized",
    "html",
    "invalid_json",
    "unsupported_version",
    "http_error",
]

_VERSION_RE = re.compile(r"^v?(?P<major>\d+)(?:\.(?P<minor>\d+))?(?:\.(?P<patch>\d+))?(?:[-+].*)?$")
_MINIMUM_MAJOR = 2


@dataclass(frozen=True)
class ServerProbe:
    """Outcome of probing ``/api/info`` (never carries secrets)."""

    ok: bool
    reason: ProbeReason
    version: str | None = None
    detail: str = ""


def parse_version(value: object) -> tuple[int, int, int] | None:
    """Parse a semver-ish version string into ``(major, minor, patch)``.

    Accepts ``"2.6.6"``, ``"v2.6.6"``, ``"2.6"``, ``"2"`` and pre-release or
    build suffixes after ``-``/``+``. Returns ``None`` for anything else
    (including non-strings and booleans).
    """
    if not isinstance(value, str):
        return None
    match = _VERSION_RE.match(value.strip())
    if match is None:
        return None
    major = int(match.group("major"))
    minor = int(match.group("minor") or 0)
    patch = int(match.group("patch") or 0)
    return (major, minor, patch)


def probe_payload(payload: object) -> ServerProbe:
    """Classify an already-decoded JSON body of ``GET /api/info``."""
    if not isinstance(payload, dict):
        return ServerProbe(
            ok=False,
            reason="invalid_json",
            detail="la respuesta de /api/info no es un objeto JSON",
        )
    raw_version = payload.get("version")
    if not isinstance(raw_version, str) or not raw_version.strip():
        return ServerProbe(
            ok=False,
            reason="invalid_json",
            detail="la respuesta de /api/info no incluye version",
        )
    version = raw_version.strip()
    parsed = parse_version(version)
    if parsed is None:
        return ServerProbe(
            ok=False,
            reason="invalid_json",
            version=version,
            detail=f"version inválida en /api/info: {version}",
        )
    if parsed[0] < _MINIMUM_MAJOR:
        return ServerProbe(
            ok=False,
            reason="unsupported_version",
            version=version,
            detail=(
                f"se requiere OpenCode v2 (version >= {_MINIMUM_MAJOR}); "
                f"/api/info reportó {version}"
            ),
        )
    return ServerProbe(ok=True, reason="ok", version=version, detail="")


def probe_text(text: str) -> ServerProbe:
    """Classify a raw ``/api/info`` body (HTML or non-JSON are rejected)."""
    if not isinstance(text, str):
        return ServerProbe(ok=False, reason="invalid_json", detail="cuerpo de /api/info inválido")
    stripped = text.strip()
    if not stripped:
        return ServerProbe(
            ok=False,
            reason="invalid_json",
            detail="respuesta vacía de /api/info",
        )
    if stripped.startswith("<"):
        return ServerProbe(
            ok=False,
            reason="html",
            detail="se recibió HTML en /api/info (se esperaba JSON de OpenCode v2)",
        )
    try:
        payload: object = json.loads(stripped)
    except (json.JSONDecodeError, ValueError):
        return ServerProbe(
            ok=False,
            reason="invalid_json",
            detail="respuesta no JSON en /api/info (se esperaba OpenCode v2)",
        )
    return probe_payload(payload)


def probe_response(
    *,
    status_code: int,
    body: str = "",
    content_type: str | None = None,
) -> ServerProbe:
    """Classify an HTTP response from ``GET /api/info``.

    Shared by the client and the manager probe so both apply the exact same
    readiness rule: only ``200`` plus JSON version >= 2 is healthy.
    """
    if status_code == 401:
        return ServerProbe(
            ok=False,
            reason="unauthorized",
            detail="GET /api/info respondió 401 (revisa OPENCODE_PASSWORD)",
        )
    if status_code != 200:
        return ServerProbe(
            ok=False,
            reason="http_error",
            detail=f"GET /api/info respondió HTTP {status_code}",
        )
    if content_type and "html" in content_type.lower():
        return ServerProbe(
            ok=False,
            reason="html",
            detail="GET /api/info respondió HTML (se esperaba JSON de OpenCode v2)",
        )
    return probe_text(body)
