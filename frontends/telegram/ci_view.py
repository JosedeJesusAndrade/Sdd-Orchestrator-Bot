"""Telegram copy for ``/pr`` and ``/wdir`` (CI commands), kept out of handlers.

``handlers/ci.py`` drives the gateway/extras and renders neutral outcomes; the
project/PR domain types and their copy live here so the handler never imports
``services.*`` (R-TG-01).
"""

from __future__ import annotations

from services.workdir_service import (
    AmbiguousWorkdirError,
    ProjectsSnapshot,
    ResolveResult,
    WorkdirNoProjectsError,
    WorkdirNotFoundError,
    WorkdirPermissionDeniedError,
    WorkdirRootNotFoundError,
)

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


def format_listing(snapshot: ProjectsSnapshot) -> str:
    """Render a projects snapshot (the Telegram view)."""
    error = snapshot.error
    if isinstance(error, WorkdirRootNotFoundError):
        return f"❌ Directorio no encontrado: `{error.root}`"
    if isinstance(error, WorkdirPermissionDeniedError):
        return "❌ Sin permisos para listar directorios."
    if isinstance(error, WorkdirNoProjectsError):
        return "⚠️ No se encontraron proyectos con `.git` en el directorio."

    lines = ["⚙️ *Proyectos disponibles:*\n"]
    for entry in snapshot.entries:
        marker = "🟢" if entry.is_current else "  "
        lines.append(f"{marker} `{entry.alias}` → {entry.name}")
    return "\n".join(lines)


def format_switch(result: ResolveResult) -> str:
    """Render a resolution result (the Telegram view)."""
    error = result.error
    if isinstance(error, WorkdirRootNotFoundError):
        return f"❌ Directorio no encontrado: `{error.root}`"
    if isinstance(error, WorkdirPermissionDeniedError):
        return "❌ Sin permisos para listar directorios."
    if isinstance(error, WorkdirNoProjectsError):
        return "⚠️ No se encontraron proyectos con `.git` en el directorio."
    if isinstance(error, AmbiguousWorkdirError):
        match_list = ", ".join(error.candidates)
        return f"⚠️ Múltiples coincidencias: {match_list}. Sé más específico."
    if isinstance(error, WorkdirNotFoundError):
        return f"❌ Proyecto no encontrado: `{result.query}`"

    assert result.entry is not None  # every failure path is handled above
    workdir = str(result.entry.path)
    return f"✅ Workdir cambiado a:\n`{workdir}`\n\nEl próximo prompt usará este proyecto."


__all__ = ["format_listing", "format_pr_error", "format_switch"]
