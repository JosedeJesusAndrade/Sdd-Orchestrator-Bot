"""Telegram copy for ``/pr`` and ``/wdir`` (CI commands), kept out of handlers.

``handlers/ci.py`` drives the gateway/extras and renders neutral DTOs; the
project/PR copy lives here so neither the handler nor this view imports
``services.*`` (R-TG-01, R-TG-INV-03).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from gateway import dto

_PR_STAGE_ERRORS: dict[str, str] = {
    "branch": "❌ Error creando rama:\n`{err}`",
    "add": "❌ Error en git add:\n`{err}`",
    "commit": "❌ Error en commit:\n`{err}`",
    "push": "❌ Error en push:\n`{err}`",
    "pr": "❌ Error creando PR:\n`{err}`",
}


def format_pr_error(stage: str | None, detail: str) -> str:
    """Map a typed PR stage failure to its Telegram copy."""
    template = _PR_STAGE_ERRORS.get(stage or "pr", _PR_STAGE_ERRORS["pr"])
    return template.format(err=detail)


def _error_copy(error: dto.WorkdirProjectErrorOut | None) -> str | None:
    """Render the shared workdir failure copy selected by ``error.kind``."""
    if error is None:
        return None
    if error.kind == "root_not_found":
        return f"❌ Directorio no encontrado: `{error.root}`"
    if error.kind == "permission_denied":
        return "❌ Sin permisos para listar directorios."
    if error.kind == "no_projects":
        return "⚠️ No se encontraron proyectos con `.git` en el directorio."
    return None


def format_listing(snapshot: dto.ProjectsSnapshotOut) -> str:
    """Render a projects snapshot DTO (the Telegram view)."""
    error_text = _error_copy(snapshot.error)
    if error_text is not None:
        return error_text

    lines = ["⚙️ *Proyectos disponibles:*\n"]
    for entry in snapshot.entries:
        marker = "🟢" if entry.is_current else "  "
        lines.append(f"{marker} `{entry.alias}` → {entry.name}")
    return "\n".join(lines)


def format_switch(result: dto.ResolveResultOut) -> str:
    """Render a resolution result DTO (the Telegram view)."""
    error_text = _error_copy(result.error)
    if error_text is not None:
        return error_text
    if result.error is not None and result.error.kind == "ambiguous":
        match_list = ", ".join(result.error.candidates)
        return f"⚠️ Múltiples coincidencias: {match_list}. Sé más específico."
    if result.error is not None and result.error.kind == "not_found":
        return f"❌ Proyecto no encontrado: `{result.query}`"

    assert result.entry is not None  # every failure path is handled above
    workdir = result.entry.path
    return f"✅ Workdir cambiado a:\n`{workdir}`\n\nEl próximo prompt usará este proyecto."


__all__ = ["format_listing", "format_pr_error", "format_switch"]
