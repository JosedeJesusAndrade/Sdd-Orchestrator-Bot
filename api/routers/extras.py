"""Core-backed Telegram extras exposed under ``/v1`` (R-TG-EXT-01).

Each route is a thin authenticated transport over one existing service:
transcriptions upload bytes (multipart or raw) to a temp file with cleanup,
pull-request helpers wrap ``PullRequestService``, active-session reset mirrors
``reset_active_session``, project presets expose ``WorkdirService.list/switch``
as discriminated DTOs, and ``/health/snapshot`` returns ``HealthSnapshotOut``
(core-only: the bot later merges its local connectivity probe).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import tempfile
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import default as email_default_policy
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from api.config import ApiSettings
from api.deps import ClientIdentity, get_core, get_settings, require_client
from api.errors import ApiError
from api.schemas import (
    HealthSnapshotOut,
    ProjectsSnapshotOut,
    PullRequestBranchNameOut,
    PullRequestBranchNameRequest,
    PullRequestCreateRequest,
    PullRequestOutcomeOut,
    ResetActiveOut,
    ResolveResultOut,
    TranscriptionOut,
    WorkdirProjectsSwitchRequest,
)
from core_config import DEFAULT_SESSION_NAME
from services.composition import CoreStack
from services.pull_request_service import NothingToCommitError, PullRequestError

router = APIRouter()

#: Hard cap for an audio upload (design default: 25 MiB).
MAX_TRANSCRIPTION_UPLOAD_BYTES = 25 * 1024 * 1024

_AUDIO_FIELDS = frozenset({"audio", "file", "voice", "upload"})


def _invalid_upload(detail: str) -> ApiError:
    return ApiError(422, "invalid_request", "validation", detail)


def _parse_multipart_audio(content_type: str, body: bytes) -> tuple[bytes, str]:
    """Extract the audio part (bytes + filename) from a multipart body."""
    envelope = (
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode()
        + body
    )
    try:
        parsed: EmailMessage = BytesParser(policy=email_default_policy).parsebytes(
            envelope
        )
    except Exception as exc:
        raise _invalid_upload("invalid multipart upload") from exc
    if not parsed.is_multipart():
        raise _invalid_upload("invalid multipart upload")

    for part in parsed.iter_parts():
        if part.get_content_disposition() != "form-data":
            continue
        filename = part.get_filename()
        field_name = part.get_param("name", header="content-disposition")
        named_audio = isinstance(field_name, str) and field_name in _AUDIO_FIELDS
        if not filename and not named_audio:
            continue
        payload = part.get_payload(decode=True)
        if isinstance(payload, bytes):
            return payload, filename or "audio.ogg"
    raise _invalid_upload("audio part is required")


def _parse_audio_upload(request: Request, body: bytes) -> tuple[bytes, str]:
    """Accept either a multipart upload or a raw audio body (``?filename=``)."""
    content_type = request.headers.get("content-type", "")
    if content_type.lower().startswith("multipart/form-data"):
        return _parse_multipart_audio(content_type, body)
    filename = (
        request.query_params.get("filename")
        or request.headers.get("x-filename")
        or "audio.ogg"
    )
    return body, filename


def _safe_suffix(filename: str) -> str:
    suffix = Path(filename).suffix
    if not suffix or len(suffix) > 10 or not suffix[1:].isalnum():
        return ".ogg"
    return suffix


def _write_temp_audio(audio: bytes, filename: str) -> str:
    fd, temp_path = tempfile.mkstemp(prefix="api_audio_", suffix=_safe_suffix(filename))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(audio)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(temp_path)
        raise
    return temp_path


@router.post("/transcriptions", response_model=TranscriptionOut)
async def transcribe_audio(
    request: Request,
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
) -> TranscriptionOut:
    """Transcribe uploaded audio bytes under the caller's identity."""
    raw_body = await request.body()
    if len(raw_body) > MAX_TRANSCRIPTION_UPLOAD_BYTES:
        raise ApiError(
            413,
            "payload_too_large",
            "validation",
            "audio upload exceeds maximum size",
        )
    audio, filename = _parse_audio_upload(request, raw_body)
    if not audio:
        raise _invalid_upload("audio upload is empty")

    temp_path = _write_temp_audio(audio, filename)
    try:
        try:
            text = await asyncio.wait_for(
                core.transcription_service.transcribe(temp_path, key=identity.cid),
                timeout=settings.request_timeout,
            )
        except TimeoutError:
            raise ApiError(504, "timeout", "dependency", "transcription timed out") from None
    finally:
        with contextlib.suppress(OSError):
            os.unlink(temp_path)
    return TranscriptionOut(text=text)


@router.post(
    "/pull-requests/branch-name",
    response_model=PullRequestBranchNameOut,
)
async def pull_request_branch_name(
    body: PullRequestBranchNameRequest,
    _identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> PullRequestBranchNameOut:
    """Generate the unique branch name ``/pr`` would use for ``title``."""
    branch_name = str(core.pull_request_service.new_branch_name(body.title))
    return PullRequestBranchNameOut(branch_name=branch_name)


@router.post("/pull-requests", response_model=PullRequestOutcomeOut)
async def create_pull_request(
    body: PullRequestCreateRequest,
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> PullRequestOutcomeOut:
    """Run the PR pipeline and return a typed outcome (never leaks errors)."""
    try:
        result = await core.pull_request_service.create(
            identity.cid, body.title, branch_name=body.branch_name
        )
    except NothingToCommitError:
        return PullRequestOutcomeOut(
            nothing_to_commit=True,
            title=body.title,
            branch_name=body.branch_name,
        )
    except PullRequestError as exc:
        return PullRequestOutcomeOut(
            title=body.title,
            branch_name=body.branch_name,
            error_stage=exc.stage,
            error_detail=exc.stderr,
        )
    return PullRequestOutcomeOut(
        created=True,
        title=result.title,
        url=result.url,
        output=result.output,
        branch_name=result.branch,
    )


@router.post("/sessions/active/reset", response_model=ResetActiveOut)
async def reset_active_session(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> ResetActiveOut:
    """Clear the active session's OpenCode id (name/model preserved)."""
    store = core.session_store
    await store.reset_session(identity.cid)
    active = await store.get_active_session(identity.cid)
    name = active.name if active is not None else DEFAULT_SESSION_NAME
    return ResetActiveOut(name=name)


@router.get("/workdir/projects", response_model=ProjectsSnapshotOut)
async def list_workdir_projects(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> ProjectsSnapshotOut:
    """List discovered ``.git`` projects with their current marker."""
    snapshot = await core.workdir_service.list(identity.cid)
    return ProjectsSnapshotOut.from_core(snapshot)


@router.post("/workdir/projects/switch", response_model=ResolveResultOut)
async def switch_workdir_project(
    body: WorkdirProjectsSwitchRequest,
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> ResolveResultOut:
    """Resolve a project query and persist the workdir on success."""
    result = await core.workdir_service.switch(identity.cid, body.query)
    return ResolveResultOut.from_core(result)


@router.get("/health/snapshot", response_model=HealthSnapshotOut)
async def health_snapshot(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> HealthSnapshotOut:
    """Return the core-side health snapshot (no local connectivity probe)."""
    snapshot = await core.health_service.snapshot(identity.cid)
    return HealthSnapshotOut.from_core(snapshot)


__all__ = ["MAX_TRANSCRIPTION_UPLOAD_BYTES", "router"]
