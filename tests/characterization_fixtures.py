"""Characterization baseline fixtures for the OpenCode v1 wire contract.

These goldens capture the OpenCode 1.19.1 wire shapes the bot speaks today
(``opencode serve`` HTTP/SSE + ``opencode`` CLI + ``opencode.db``). The
characterization tests assert BOT-VISIBLE behavior through them so the v2.6.6
migration can add v2 variants next to the v1 constants while keeping the same
domain expectations.

Rules for this module:
  - Pure data/builders only: no I/O, no network, no production imports.
  - Do not encode volatile details (timings, absolute host paths).
  - Keep each golden clearly versioned (``V1_*``) so a v2 fixture can be added
    beside it without rewriting the domain assertions.
"""

from __future__ import annotations

import json
from typing import Any

V1_SESSION_ID = "ses_char0000000000000001"
V1_OTHER_SESSION_ID = "ses_char0000000000000002"
V1_WORKDIR = "C:/workspace/demo"

# ── GET /session/{id}/message (v1: bare array of {info, parts}) ─────────

V1_MESSAGE_PAYLOAD: list[dict[str, Any]] = [
    {
        "info": {"id": "msg_u1", "role": "user", "time": {"created": 1_700_000_001_000}},
        "parts": [{"type": "text", "text": "Pregunta"}],
    },
    {
        "info": {"id": "msg_a1", "role": "assistant", "time": {"created": 1_700_000_002_000}},
        "parts": [
            {"type": "reasoning", "text": "cadena de pensamiento privada"},
            {"type": "tool", "tool": "bash", "state": {"output": "ruido"}},
            {"type": "text", "text": "Uno"},
            {"type": "text", "text": "Dos"},
        ],
    },
    {
        "info": {"id": "msg_a2", "role": "assistant", "time": {"created": 1_700_000_003_000}},
        "parts": [{"type": "reasoning", "text": "solo razono"}],
    },
    {
        "info": {"id": "msg_a_empty", "role": "assistant", "time": {"created": 1_700_000_004_000}},
        "parts": [{"type": "text", "text": "   "}],
    },
    {
        "info": {"id": "msg_u2", "role": "user", "time": {"created": 1_700_000_005_000}},
        "parts": [{"type": "text", "text": "Seguimiento"}],
    },
    {
        "info": {"id": "msg_a3", "role": "assistant"},
        "parts": [{"type": "text", "text": "Final"}],
    },
]

# ── GET /config/providers (v1: providers[].models map) ──────────────────


def v1_model(
    model_id: str,
    provider_id: str,
    *,
    name: str | None = None,
    status: str = "active",
    text: bool = True,
) -> dict[str, Any]:
    return {
        "id": model_id,
        "providerID": provider_id,
        "name": name or model_id,
        "status": status,
        "capabilities": {"output": {"text": text}},
    }


V1_PROVIDERS_PAYLOAD: dict[str, Any] = {
    "providers": [
        {
            "id": "deepseek",
            "name": "DeepSeek",
            "source": "config",
            "key": "sk-real-deepseek",
            "models": {
                "deepseek-flash": v1_model("deepseek-flash", "deepseek", name="DeepSeek Flash"),
                "legacy": v1_model("legacy", "deepseek", status="deprecated"),
                "vision": v1_model("vision", "deepseek", text=False),
            },
        },
        {
            "id": "minimax",
            "name": "MiniMax",
            "source": "api",
            "key": "sk-real-minimax",
            "models": {"MiniMax-M3": v1_model("MiniMax-M3", "minimax")},
        },
        {
            "id": "openai",
            "name": "OpenAI",
            "source": "env",
            "key": "your_openai_key_here",
            "models": {"gpt-5.6-sol": v1_model("gpt-5.6-sol", "openai")},
        },
        {
            "id": "github-copilot",
            "name": "GitHub Copilot",
            "source": "custom",
            "options": {"apiKey": ""},
            "models": {"claude-opus-5.5": v1_model("claude-opus-5.5", "github-copilot")},
        },
    ],
    "default": {"deepseek": "deepseek-flash"},
}

# ── `opencode run --format json` (v1 NDJSON) ────────────────────────────


def v1_cli_event(
    event_type: str,
    *,
    session_id: str | None = V1_SESSION_ID,
    part: dict[str, Any] | None = None,
    **extra: Any,
) -> str:
    """Render one NDJSON line; ``session_id=None`` omits the top-level id."""
    import json

    event: dict[str, Any] = {"type": event_type}
    if session_id is not None:
        event["sessionID"] = session_id
    if part is not None:
        event["part"] = part
    event.update(extra)
    return json.dumps(event)


V1_CLI_RUN_NDJSON = (
    "\n".join(
        [
            v1_cli_event(
                "step_start",
                part={"id": "prt_1", "type": "step-start", "sessionID": V1_SESSION_ID},
            ),
            v1_cli_event(
                "text",
                part={
                    "id": "prt_2",
                    "type": "text",
                    "sessionID": V1_SESSION_ID,
                    "text": "Primer bloque",
                },
            ),
            v1_cli_event(
                "tool_use",
                part={
                    "id": "prt_3",
                    "type": "tool",
                    "tool": "bash",
                    "state": {"output": "no visible"},
                },
            ),
            v1_cli_event(
                "reasoning",
                part={"id": "prt_4", "type": "reasoning", "text": "no visible"},
            ),
            v1_cli_event(
                "text",
                part={
                    "id": "prt_5",
                    "type": "text",
                    "sessionID": V1_SESSION_ID,
                    "text": "Segundo bloque",
                },
            ),
            v1_cli_event(
                "step_finish",
                part={"id": "prt_6", "type": "step-finish", "reason": "stop"},
            ),
        ]
    )
    + "\n"
)

# ── `opencode session list` (v1 table text) ─────────────────────────────

V1_SESSION_LIST_OUTPUT = (
    "ses_char0001  Mi sesión de prueba  12:34\nses_char0002  Otra sesión  11:30 · 19/5/2026\n"
)

# ── SSE event builders (v1: {id, type, properties}) ─────────────────────


def v1_event(
    event_type: str,
    properties: dict[str, Any],
    event_id: str = "",
) -> dict[str, Any]:
    return {"id": event_id, "type": event_type, "properties": properties}


def v1_delta(
    text: str,
    *,
    part_id: str = "p1",
    session_id: str = V1_SESSION_ID,
    field: str = "text",
    event_id: str = "",
) -> dict[str, Any]:
    return v1_event(
        "message.part.delta",
        {
            "sessionID": session_id,
            "partID": part_id,
            "field": field,
            "delta": text,
        },
        event_id,
    )


def v1_part_updated(
    part_id: str,
    part_type: str,
    text: str = "",
    *,
    session_id: str = V1_SESSION_ID,
    message_id: str | None = None,
    event_id: str = "",
) -> dict[str, Any]:
    part: dict[str, Any] = {
        "id": part_id,
        "type": part_type,
        "text": text,
        "sessionID": session_id,
    }
    if message_id is not None:
        part["messageID"] = message_id
    return v1_event("message.part.updated", {"sessionID": session_id, "part": part}, event_id)


def v1_message_updated(
    message_id: str,
    role: str,
    *,
    session_id: str = V1_SESSION_ID,
    completed: bool = False,
    finish: str | None = None,
    event_id: str = "",
) -> dict[str, Any]:
    info: dict[str, Any] = {"id": message_id, "role": role, "sessionID": session_id}
    if completed:
        info["time"] = {"created": 1, "completed": 2}
    if finish is not None:
        info["finish"] = finish
    return v1_event("message.updated", {"sessionID": session_id, "info": info}, event_id)


def v1_idle(session_id: str = V1_SESSION_ID, *, event_id: str = "") -> dict[str, Any]:
    return v1_event("session.idle", {"sessionID": session_id}, event_id)


def v1_permission_properties(
    request_id: str = "per_v1_1",
    *,
    session_id: str | None = V1_SESSION_ID,
) -> dict[str, Any]:
    properties: dict[str, Any] = {
        "id": request_id,
        "permission": "bash",
        "patterns": ["git commit *", 42],
        "metadata": {"command": "git commit -m x"},
        "always": ["git commit *"],
        "tool": {"messageID": "msg_1", "callID": "call_1"},
    }
    if session_id is not None:
        properties["sessionID"] = session_id
    return properties


def v1_permission_event(
    request_id: str = "per_v1_1",
    *,
    session_id: str | None = V1_SESSION_ID,
    event_id: str = "",
) -> dict[str, Any]:
    return v1_event(
        "permission.asked",
        v1_permission_properties(request_id, session_id=session_id),
        event_id,
    )


# ── OpenCode v2 (2.6.6) golden wire fixtures ────────────────────────────

V2_VERSION = "2.6.6"
V2_SESSION_ID = "ses_char0000000000000001"
V2_OTHER_SESSION_ID = "ses_char0000000000000002"
V2_WORKDIR = "C:/workspace/demo"

V2_SERVER_INFO: dict[str, Any] = {"version": V2_VERSION}

V2_SESSION_INFO: dict[str, Any] = {
    "data": {
        "id": V2_SESSION_ID,
        "title": "Mi sesión",
        "location": {"directory": V2_WORKDIR},
        "model": {
            "providerID": "deepseek",
            "id": "deepseek-flash",
            "variant": "high",
        },
        "agent": "build",
        "time": {"created": 1_700_000_000_000, "updated": 1_700_000_001_000},
    },
    "cursor": {"previous": None, "next": None},
}

# GET /api/session/{id}/message -> {data: Session.Message.Info[], cursor}
V2_MESSAGE_PAYLOAD: dict[str, Any] = {
    "data": [
        {
            "id": "msg_u1",
            "type": "user",
            "time": {"created": 1_700_000_001_000},
            "text": "Pregunta",
            "files": [],
            "agents": [],
            "skills": [],
        },
        {
            "id": "msg_a1",
            "type": "assistant",
            "time": {"created": 1_700_000_002_000},
            "agent": "build",
            "model": {"providerID": "deepseek", "id": "deepseek-flash"},
            "content": [
                {"type": "reasoning", "text": "cadena de pensamiento privada"},
                {"type": "tool", "id": "call_1", "name": "bash", "state": {"output": "ruido"}},
                {"type": "text", "text": "Uno"},
                {"type": "text", "text": "Dos"},
            ],
        },
        {
            "id": "msg_a2",
            "type": "assistant",
            "time": {"created": 1_700_000_003_000},
            "content": [{"type": "reasoning", "text": "solo razono"}],
        },
        {
            "id": "msg_a_empty",
            "type": "assistant",
            "time": {"created": 1_700_000_004_000},
            "content": [{"type": "text", "text": "   "}],
        },
        {
            "id": "msg_u2",
            "type": "user",
            "time": {"created": 1_700_000_005_000},
            "text": "Seguimiento",
        },
        {
            "id": "msg_a3",
            "type": "assistant",
            "content": [{"type": "text", "text": "Final"}],
        },
        {
            "id": "msg_system",
            "type": "system",
            "text": "no visible",
        },
        {
            "id": "msg_idle",
            "type": "idle",
            "text": "no visible",
        },
        {
            "id": "msg_synthetic",
            "type": "synthetic",
            "role": "assistant",
            "content": [{"type": "text", "text": "no visible"}],
        },
    ],
    "cursor": {"previous": None, "next": None},
}

# Permission.Request (v2: action/resources/save/source)
V2_PERMISSION_REQUEST: dict[str, Any] = {
    "id": "per_1",
    "sessionID": V2_SESSION_ID,
    "action": "bash",
    "resources": ["rm"],
    "save": ["rm"],
    "metadata": {"command": "rm"},
    "source": {"type": "tool", "messageID": "msg_a1", "id": "call_1"},
    "message": "¿Permitir?",
}


def v2_permission_request(
    request_id: str = "per_2",
    *,
    session_id: str | None = V2_SESSION_ID,
    action: str = "edit",
    resources: list[Any] | None = None,
    save: list[Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": request_id,
        "action": action,
        "resources": resources if resources is not None else ["*.py", 42],
        "save": save if save is not None else ["*.py"],
    }
    if session_id is not None:
        payload["sessionID"] = session_id
    return payload


# SSE frames (live flat JSON, OpenAPI envelope, string data, noise, heartbeat)
V2_SSE_DELTA_EVENT: dict[str, Any] = {
    "id": "evt_text_delta",
    "created": 1_700_000_002_000,
    "type": "session.text.delta",
    "data": {
        "sessionID": V2_SESSION_ID,
        "assistantMessageID": "msg_a1",
        "ordinal": 0,
        "delta": "Hola",
    },
}


def v2_event(
    event_type: str,
    data: dict[str, Any],
    *,
    event_id: str = "",
    created: int | None = 1_700_000_000_000,
) -> dict[str, Any]:
    event: dict[str, Any] = {"id": event_id, "type": event_type, "data": data}
    if created is not None:
        event["created"] = created
    return event


def v2_sse_frame(event: dict[str, Any] | str, *, event_name: str | None = None) -> str:
    payload = event if isinstance(event, str) else json.dumps(event)
    prefix = f"event: {event_name}\n" if event_name else ""
    return f"{prefix}data: {payload}\n\n"


V2_SSE_FLAT_FRAME = v2_sse_frame(V2_SSE_DELTA_EVENT)
V2_SSE_ENVELOPE_FRAME = v2_sse_frame(
    {
        "id": "evt_env",
        "event": "session.text.delta",
        "data": V2_SSE_DELTA_EVENT["data"],
    }
)
V2_SSE_STRING_DATA_FRAME = v2_sse_frame(
    {
        "id": "evt_str",
        "event": "session.text.delta",
        "data": json.dumps(V2_SSE_DELTA_EVENT["data"]),
    }
)
V2_SSE_SERVER_CONNECTED_FRAME = v2_sse_frame(
    v2_event("server.connected", {"stream": "evt_stream"}, event_id="evt_conn")
)
V2_SSE_HEARTBEAT_FRAME = ": heartbeat\n\n"

# Normalized v2 events (shape yielded by the client): {"id","type","session_id","data"}
V2_ASSISTANT_MESSAGE_ID = "msg_a1"


def v2_server_event(
    event_type: str,
    data: dict[str, Any],
    *,
    event_id: str = "",
    session_id: str | None = V2_SESSION_ID,
) -> dict[str, Any]:
    """Build one normalized event as the backend consumes it."""
    payload = dict(data)
    if session_id is not None:
        payload.setdefault("sessionID", session_id)
    raw_session = payload.get("sessionID")
    normalized_session = raw_session if isinstance(raw_session, str) and raw_session else None
    return {
        "id": event_id,
        "type": event_type,
        "session_id": normalized_session,
        "data": payload,
    }


def v2_text_started(
    *,
    message_id: str = V2_ASSISTANT_MESSAGE_ID,
    ordinal: int = 0,
    session_id: str = V2_SESSION_ID,
    event_id: str = "",
) -> dict[str, Any]:
    return v2_server_event(
        "session.text.started",
        {"assistantMessageID": message_id, "ordinal": ordinal},
        event_id=event_id,
        session_id=session_id,
    )


def v2_text_delta(
    delta: str,
    *,
    message_id: str = V2_ASSISTANT_MESSAGE_ID,
    ordinal: int = 0,
    session_id: str = V2_SESSION_ID,
    event_id: str = "",
) -> dict[str, Any]:
    return v2_server_event(
        "session.text.delta",
        {"assistantMessageID": message_id, "ordinal": ordinal, "delta": delta},
        event_id=event_id,
        session_id=session_id,
    )


def v2_text_ended(
    text: str,
    *,
    message_id: str = V2_ASSISTANT_MESSAGE_ID,
    ordinal: int = 0,
    session_id: str = V2_SESSION_ID,
    event_id: str = "",
) -> dict[str, Any]:
    return v2_server_event(
        "session.text.ended",
        {"assistantMessageID": message_id, "ordinal": ordinal, "text": text},
        event_id=event_id,
        session_id=session_id,
    )


def v2_reasoning_delta(
    delta: str,
    *,
    message_id: str = V2_ASSISTANT_MESSAGE_ID,
    ordinal: int = 0,
    session_id: str = V2_SESSION_ID,
    event_id: str = "",
) -> dict[str, Any]:
    return v2_server_event(
        "session.reasoning.delta",
        {"assistantMessageID": message_id, "ordinal": ordinal, "delta": delta},
        event_id=event_id,
        session_id=session_id,
    )


def v2_reasoning_ended(
    text: str,
    *,
    message_id: str = V2_ASSISTANT_MESSAGE_ID,
    ordinal: int = 0,
    session_id: str = V2_SESSION_ID,
    event_id: str = "",
) -> dict[str, Any]:
    return v2_server_event(
        "session.reasoning.ended",
        {"assistantMessageID": message_id, "ordinal": ordinal, "text": text},
        event_id=event_id,
        session_id=session_id,
    )


def v2_tool_event(
    event_type: str = "session.tool.called",
    *,
    session_id: str = V2_SESSION_ID,
    event_id: str = "",
) -> dict[str, Any]:
    return v2_server_event(
        event_type,
        {"tool": "bash", "state": {"output": "ruido interno"}},
        event_id=event_id,
        session_id=session_id,
    )


def v2_execution(
    event_type: str = "session.execution.succeeded",
    *,
    session_id: str = V2_SESSION_ID,
    event_id: str = "",
) -> dict[str, Any]:
    return v2_server_event(event_type, {}, event_id=event_id, session_id=session_id)


def v2_execution_failed(
    message: str,
    *,
    error_type: str = "QuotaExceeded",
    session_id: str = V2_SESSION_ID,
    event_id: str = "",
) -> dict[str, Any]:
    return v2_server_event(
        "session.execution.failed",
        {"error": {"type": error_type, "message": message}},
        event_id=event_id,
        session_id=session_id,
    )


def v2_idle(*, session_id: str = V2_SESSION_ID, event_id: str = "") -> dict[str, Any]:
    return v2_server_event("session.idle", {}, event_id=event_id, session_id=session_id)


def v2_permission_asked(
    request_id: str = "per_1",
    *,
    session_id: str | None = V2_SESSION_ID,
    message: str | None = "¿Permitir?",
    event_id: str = "",
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": request_id,
        "action": "bash",
        "resources": ["git commit *"],
        "save": ["git commit *"],
        "metadata": {"command": "git commit -m x"},
        "source": {"type": "tool", "messageID": "msg_1", "id": "call_1"},
    }
    if message is not None:
        data["message"] = message
    return v2_server_event(
        "permission.asked",
        data,
        event_id=event_id,
        session_id=session_id,
    )


def v2_permission_replied(
    request_id: str = "per_1",
    *,
    session_id: str = V2_SESSION_ID,
    reply: str = "once",
    event_id: str = "",
) -> dict[str, Any]:
    return v2_server_event(
        "permission.replied",
        {"requestID": request_id, "reply": reply},
        event_id=event_id,
        session_id=session_id,
    )


# ── v2 model catalog: GET /api/provider + GET /api/model?types=chat ─────


def v2_provider(
    provider_id: str,
    *,
    name: str | None = None,
    activation: str = "enabled",
) -> dict[str, Any]:
    return {
        "id": provider_id,
        "name": name or provider_id,
        "activation": activation,
        "package": f"@opencode/{provider_id}",
    }


def v2_model(
    model_id: str,
    provider_id: str,
    *,
    name: str | None = None,
    status: str = "active",
    model_type: str = "chat",
    enabled: bool = True,
    output: Any = None,
) -> dict[str, Any]:
    return {
        "id": model_id,
        "modelID": model_id,
        "providerID": provider_id,
        "name": name or model_id,
        "type": model_type,
        "enabled": enabled,
        "status": status,
        "capabilities": {"output": ["text"] if output is None else output},
    }


V2_PROVIDER_LOCATION: dict[str, str] = {"directory": V2_WORKDIR}
V2_PROVIDERS_PAYLOAD: dict[str, Any] = {
    "location": dict(V2_PROVIDER_LOCATION),
    "data": [
        v2_provider("deepseek", name="DeepSeek", activation="enabled"),
        v2_provider("minimax", name="MiniMax", activation="auto"),
        v2_provider("openai", name="OpenAI", activation="disabled"),
    ],
}
V2_MODELS_PAYLOAD: dict[str, Any] = {
    "location": dict(V2_PROVIDER_LOCATION),
    "data": [
        v2_model("deepseek-flash", "deepseek", name="DeepSeek Flash"),
        v2_model("legacy", "deepseek", status="deprecated"),
        v2_model("beta-model", "deepseek", status="beta"),
        v2_model("vision", "deepseek", output=[]),
        v2_model("MiniMax-M3", "minimax"),
        v2_model("gpt-5.6-sol", "openai"),
    ],
}
# Shape returned by OpenCodeServerClient.list_providers() to the catalog.
V2_CATALOG_PAYLOAD: dict[str, Any] = {
    "providers": V2_PROVIDERS_PAYLOAD["data"],
    "models": V2_MODELS_PAYLOAD["data"],
}

# ── `opencode run --format json` (v2 NDJSON) ────────────────────────────


def v2_cli_event(
    event_type: str,
    *,
    session_id: str | None = V2_SESSION_ID,
    part: dict[str, Any] | None = None,
    error: dict[str, Any] | str | None = None,
    timestamp: int = 1_700_000_000_000,
    **extra: Any,
) -> str:
    event: dict[str, Any] = {"type": event_type, "timestamp": timestamp}
    if session_id is not None:
        event["sessionID"] = session_id
    if part is not None:
        event["part"] = part
    if error is not None:
        event["error"] = error
    event.update(extra)
    return json.dumps(event)


V2_CLI_RUN_NDJSON = (
    "\n".join(
        [
            v2_cli_event(
                "step_start",
                part={"id": "prt_1", "type": "step-start"},
            ),
            v2_cli_event(
                "text",
                part={"id": "prt_2", "type": "text", "text": "Primer bloque"},
            ),
            v2_cli_event(
                "reasoning",
                part={"id": "prt_3", "type": "reasoning", "text": "no visible"},
            ),
            v2_cli_event(
                "tool_use",
                part={
                    "id": "prt_4",
                    "type": "tool",
                    "tool": "bash",
                    "state": {"output": "no visible"},
                },
            ),
            v2_cli_event(
                "text",
                part={"id": "prt_5", "type": "text", "text": "Segundo bloque"},
            ),
            v2_cli_event(
                "retry",
                part={"id": "prt_6", "type": "retry"},
            ),
            v2_cli_event(
                "background_wait",
                part={"id": "prt_7", "type": "background-wait"},
            ),
            v2_cli_event(
                "step_finish",
                part={"id": "prt_8", "type": "step-finish", "reason": "stop"},
            ),
        ]
    )
    + "\n"
)

V2_CLI_ERROR_NDJSON = (
    v2_cli_event(
        "error",
        error={"type": "ProviderError", "message": "boom"},
    )
    + "\n"
)
