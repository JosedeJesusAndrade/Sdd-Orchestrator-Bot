"""``ApiPermissionPresenter`` + ``SessionConvIndex`` tests (task 6.2)."""

from __future__ import annotations

from api.permission_presenter import (
    ApiPermissionPresenter,
    SessionConvIndex,
    resolved_via,
)
from api.sse import EventBroker
from services.conversation import make_conversation_key
from services.permissions import PermissionDecision, PermissionRequest

_CID = make_conversation_key("api", "dev1")


def _request(
    request_id: str = "perm-1",
    session_id: str = "ses_1",
    *,
    metadata: dict[str, object] | None = None,
) -> PermissionRequest:
    return PermissionRequest(
        id=request_id,
        session_id=session_id,
        permission="bash",
        patterns=("ls", "git commit *"),
        metadata=metadata if metadata is not None else {"agent": "build", "command": "ls -la"},
        always=("git",),
        message_id=None,
        call_id=None,
    )


def _events(broker: EventBroker, cid: str) -> list[tuple[str, dict[str, object]]]:
    sink = broker.peek(cid)
    if sink is None:
        return []
    return [(event.type, event.payload) for event in sink.replay(0).events]


def test_index_register_get_forget() -> None:
    index = SessionConvIndex()
    assert index.get("ses_1") is None
    index.register("ses_1", _CID)
    assert index.get("ses_1") == _CID
    assert len(index) == 1
    index.forget("ses_1")
    assert index.get("ses_1") is None
    index.register("", _CID)
    assert len(index) == 0


def test_index_owns_follows_the_latest_registration() -> None:
    index = SessionConvIndex()
    other = make_conversation_key("telegram", "222")
    index.register("ses_tg", _CID)
    assert index.owns("ses_tg", _CID) is True
    assert index.owns("ses_tg", other) is False

    index.register("ses_tg", other)
    assert index.owns("ses_tg", other) is True
    assert index.owns("ses_tg", _CID) is False
    index.forget("ses_tg")
    assert index.owns("ses_tg", other) is False


async def test_show_emits_permission_asked_payload() -> None:
    broker = EventBroker()
    index = SessionConvIndex()
    index.register("ses_1", _CID)
    presenter = ApiPermissionPresenter(broker, index)

    await presenter.show(_request())

    events = _events(broker, str(_CID))
    assert [event_type for event_type, _ in events] == ["permission.asked"]
    payload = events[0][1]
    assert payload == {
        "request_id": "perm-1",
        "permission": "bash",
        "patterns": ["ls", "git commit *"],
        "agent": "build",
        "metadata_summary": "ls -la",
    }


async def test_bound_view_registers_created_session_for_permission_routing() -> None:
    """A draft turn's created ses_ routes permission.asked to its conversation."""
    from api.chat_view import ApiChatView
    from api.sse import ConversationEventSink

    broker = EventBroker()
    index = SessionConvIndex()
    sink = ConversationEventSink(str(_CID))
    view = ApiChatView(
        _CID,
        "t-draft",
        sink,
        session_name="chat-1",
        on_session_id=lambda session_id: index.register(session_id, _CID),
    )
    view.bind_session_id("ses_new_draft")
    presenter = ApiPermissionPresenter(broker, index)

    await presenter.show(_request(request_id="perm-new", session_id="ses_new_draft"))

    assert index.get("ses_new_draft") == _CID
    events = _events(broker, str(_CID))
    assert [event_type for event_type, _ in events] == ["permission.asked"]
    assert events[0][1]["request_id"] == "perm-new"


async def test_show_ignores_unknown_session() -> None:
    broker = EventBroker()
    presenter = ApiPermissionPresenter(broker, SessionConvIndex())

    await presenter.show(_request(session_id="telegram:1"))

    assert broker.has_sink(str(_CID)) is False


async def test_resolve_emits_permission_resolved() -> None:
    broker = EventBroker()
    index = SessionConvIndex()
    index.register("ses_1", _CID)
    presenter = ApiPermissionPresenter(broker, index)

    await presenter.show(_request())
    await presenter.resolve("perm-1", PermissionDecision(reply="always"))

    events = _events(broker, str(_CID))
    assert [event_type for event_type, _ in events] == [
        "permission.asked",
        "permission.resolved",
    ]
    assert events[1][1] == {
        "request_id": "perm-1",
        "reply": "always",
        "timed_out": False,
        "via": "ui",
    }


async def test_resolve_without_show_is_a_noop() -> None:
    broker = EventBroker()
    presenter = ApiPermissionPresenter(broker, SessionConvIndex())

    await presenter.resolve("perm-unknown", PermissionDecision(reply="once"))

    assert broker.sink_count == 0


async def test_timeout_decision_reports_via_timeout() -> None:
    broker = EventBroker()
    index = SessionConvIndex()
    index.register("ses_1", _CID)
    presenter = ApiPermissionPresenter(broker, index)

    await presenter.show(_request())
    await presenter.resolve("perm-1", PermissionDecision(reply="reject", timed_out=True))

    resolved = _events(broker, str(_CID))[-1][1]
    assert resolved["timed_out"] is True
    assert resolved["via"] == "timeout"


def test_resolved_via_labels() -> None:
    assert resolved_via(PermissionDecision(reply="once")) == "ui"
    assert resolved_via(PermissionDecision(reply="reject", timed_out=True)) == "timeout"
    assert resolved_via(PermissionDecision(reply="reject", cancelled=True)) == "cancel"
    assert (
        resolved_via(PermissionDecision(reply="reject", cancelled=True, turn_ended=True))
        == "turn_ended"
    )
