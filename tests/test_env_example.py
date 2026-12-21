"""``.env.example`` must be complete, current, and secret-free (finding #4/#13).

The example is part of the onboarding contract: every variable the app reads
must appear (commented or active) with a safe placeholder, and no real secret
may ever be committed.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_EXAMPLE = PROJECT_ROOT / ".env.example"

#: Every variable read by the app (config.py + bot.py). Keep this in sync.
EXPECTED_KEYS = {
    "TELEGRAM_BOT_TOKEN",
    "ALLOWED_CHAT_IDS",
    "OPENCODE_BACKEND",
    "OPENCODE_WORKDIR",
    "OPENCODE_TIMEOUT",
    "OPENCODE_CMD",
    "OPENCODE_PERMISSION_TIMEOUT",
    "OPENCODE_SERVER_HOST",
    "OPENCODE_SERVER_PORT",
    "OPENCODE_PASSWORD",
    "OPENCODE_SERVER_PASSWORD",
    "OPENCODE_SERVER_BINARY",
    "OPENCODE_SERVER_ALLOW_REMOTE",
    "OPENAI_API_KEY",
    "BOT_LOG_FORMAT",
    "BOT_LOG_FILE",
    "EXPLORE_DB",
    # HTTP/SSE API (api/config.py + core_config.py). API_ENABLED defaults OFF.
    "API_ENABLED",
    "API_HOST",
    "API_PORT",
    "API_BASE_URL",
    "API_CORS_ORIGINS",
    "API_PAIRING_TTL",
    "API_TOKENS_PATH",
    "API_STATE_DB",
    "API_STREAM_DELTA_FLUSH_MS",
    "API_EVENT_LOG_MAX_EVENTS",
    "API_EVENT_LOG_TTL_SECONDS",
    "FLET_STREAM_MAX_FPS",
    "TELEGRAM_STREAM_EDIT_INTERVAL_S",
    "API_SSE_HEARTBEAT",
    "API_SSE_MAX_BUFFER",
    "API_SSE_RETRY_MS",
    "API_SSE_ALLOW_QUERY_TOKEN",
    "API_MAX_CONCURRENT_TURNS",
    "API_PER_CLIENT_MAX_CONCURRENT_TURNS",
    "API_ENGINE_CAPACITY_PATH",
    "API_REQUEST_TIMEOUT",
    "API_IDEMPOTENCY_WINDOW",
    "API_LOCK_PATH",
}

_KEY_RE = re.compile(r"^\s*#?\s*([A-Z][A-Z0-9_]*)=", re.MULTILINE)


@pytest.fixture(scope="module")
def content() -> str:
    assert ENV_EXAMPLE.is_file(), ".env.example missing at the repository root"
    return ENV_EXAMPLE.read_text(encoding="utf-8")


def test_env_example_contract(content: str) -> None:
    keys = set(_KEY_RE.findall(content))
    assert keys == EXPECTED_KEYS

    # The three secret-bearing variables must use empty placeholders. The
    # preferred v2 password is active; the legacy fallback stays documented
    # commented with an empty placeholder.
    for key in ("TELEGRAM_BOT_TOKEN", "OPENCODE_PASSWORD", "OPENAI_API_KEY"):
        assert re.search(rf"^{key}=$", content, re.MULTILINE), (
            f"{key} must have an empty placeholder"
        )
    assert re.search(r"^# OPENCODE_SERVER_PASSWORD=$", content, re.MULTILINE), (
        "legacy OPENCODE_SERVER_PASSWORD must stay documented commented"
    )
    # Cheap guards against pasting a real token by accident.
    assert not re.search(r"\d{8,10}:[A-Za-z0-9_-]{30,}", content)
    assert not re.search(r"\bsk-[A-Za-z0-9]{16,}", content)
    assert not re.search(r"\bntn_[A-Za-z0-9]{20,}", content)

    assert "OPENCODE_PERMISSION_TIMEOUT=0" in content

    assert "OPENCODE_BACKEND=server" in content
    assert "OPENCODE_SERVER_HOST=127.0.0.1" in content
    assert "OPENCODE_SERVER_PORT=4096" in content
    assert "OPENCODE_TIMEOUT=300" in content
    assert "BOT_LOG_FORMAT=text" in content
    assert "API_STATE_DB=data/api_state.db" in content
    assert "API_STREAM_DELTA_FLUSH_MS=50" in content
    assert "API_EVENT_LOG_MAX_EVENTS=512" in content
    assert "API_EVENT_LOG_TTL_SECONDS=86400" in content
    assert "FLET_STREAM_MAX_FPS=20" in content
    assert "TELEGRAM_STREAM_EDIT_INTERVAL_S=1.0" in content


def test_env_example_documents_two_process_split_and_chat_tokens(content: str) -> None:
    for needle in (
        "api_main.py",
        "bot.py",
        "provision_chat_token.py",
        "data/telegram_tokens.json",
        "API_ENABLED es flag de readiness",
        "API_BASE_URL",
    ):
        assert needle in content, f".env.example missing guidance: {needle}"
