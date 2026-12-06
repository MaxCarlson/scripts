"""Offline tests for the standalone AGY PreInvocation messaging adapter."""

from __future__ import annotations

import io
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from time import perf_counter
from types import SimpleNamespace

import pytest

from agent_continuity.agy_messaging_hook import (
    MAX_HOOK_INPUT_BYTES,
    HookInputError,
    parse_preinvocation_payload,
    run_stdio_hook,
)
from agent_continuity.dispatcher import DispatcherService
from agent_continuity.messaging import DeliveryStatus, MessageStore, RecipientSelection, resolve_message_recipients
from agent_continuity.runtime_discovery import EvidenceAvailability, MatchStatus, ProcessIdentity, ProcessLiveness


def _add_agy_agent(dispatcher: DispatcherService, *, name: str, conversation_id: str) -> dict[str, object]:
    dispatcher.create_gui("AGY hook tests", apply=True)
    dispatcher.create_slot(gui="AGY hook tests", name=name, apply=True)
    dispatcher.attach_session(
        gui="AGY hook tests", name=name, provider="agy", session_id=conversation_id, apply=True,
    )
    slot = dispatcher.get_slot(gui="AGY hook tests", name=name)
    activation = slot["current"]
    terminal_launch_id = f"launch-{name}"
    dispatcher.record_terminal_launch(
        {
            "launch_id": terminal_launch_id,
            "terminal_session_id": str(uuid.uuid4()),
            "slot_id": slot["slot_id"],
            "slot_name": name,
            "gui_id": slot["gui_id"],
            "gui_alias": "AGY hook tests",
            "provider": "agy",
            "native_session_id": conversation_id,
            "environment_id": activation["environment_id"],
            "launch_started_at": "2026-12-02T00:00:00+00:00",
            "status": "running",
        }
    )
    return slot


def _bind_exact_runtime(dispatcher: DispatcherService, session_ids: tuple[str, ...]) -> None:
    observations = {}
    for index, session_id in enumerate(session_ids, start=1):
        slot = next(
            row
            for gui in dispatcher.list_guis(active_only=False)
            for row in dispatcher.list_slots(gui=gui["gui_id"], active_only=False)
            if row["current_session_id"] == session_id and row["current_provider"] == "agy"
        )
        key = ("agy", slot["current_environment_id"], session_id)
        observations[key] = SimpleNamespace(
            captured_at=datetime.now(UTC),
            process_session_match=MatchStatus.EXACT,
            process_liveness=ProcessLiveness.RUNNING,
            process_availability=EvidenceAvailability.COMPLETE,
            identity_conflict=False,
            evidence_conflict=False,
            management=None,
            processes=(SimpleNamespace(identity=ProcessIdentity(800 + index, 123_000 + index, 0)),),
        )
    dispatcher.observe_runtime_sessions = lambda requests: {
        key: observations[key] for key in requests if key in observations
    }
    dispatcher.observe_runtime_session = lambda provider, environment_id, session_id: observations.get(
        (provider, environment_id, session_id)
    )


def _dispatcher(home_dir, *, names: tuple[str, ...] = ("Builder",)) -> DispatcherService:
    dispatcher = DispatcherService(home_dir=home_dir)
    session_ids = tuple(f"conversation-{index}" for index in range(1, len(names) + 1))
    for name, conversation_id in zip(names, session_ids, strict=True):
        _add_agy_agent(dispatcher, name=name, conversation_id=conversation_id)
    _bind_exact_runtime(dispatcher, session_ids)
    return dispatcher


def _payload(conversation_id: str, **extra: object) -> str:
    return json.dumps(
        {
            "hookEventName": "PreInvocation",
            "conversationId": conversation_id,
            "invocationNum": 0,
            "initialNumSteps": 1,
            **extra,
        }
    )


def _run(home_dir, dispatcher: DispatcherService, conversation_id: str) -> tuple[int, dict[str, object], str]:
    output = io.StringIO()
    diagnostic = io.StringIO()
    code = run_stdio_hook(
        io.StringIO(_payload(conversation_id)),
        output,
        diagnostic,
        home_dir=home_dir,
        dispatcher_factory=lambda _home: dispatcher,
    )
    return code, json.loads(output.getvalue()), diagnostic.getvalue()


def test_parse_hook_requires_bounded_native_preinvocation_identity() -> None:
    context = parse_preinvocation_payload(
        _payload("opaque-conversation-id", lastUserInput="private prompt", transcriptPath="/private/path")
    )
    assert context.conversation_id == "opaque-conversation-id"
    assert parse_preinvocation_payload(_payload("opaque-conversation-id").encode()) == context

    with pytest.raises(HookInputError):
        parse_preinvocation_payload("{" + '"conversationId":"private-session"')
    with pytest.raises(HookInputError):
        parse_preinvocation_payload(_payload("conversation-1", hookEventName="PostInvocation"))
    with pytest.raises(HookInputError):
        parse_preinvocation_payload(" " * (MAX_HOOK_INPUT_BYTES + 1))


def test_hook_routes_only_the_exact_conversation_and_keeps_other_inbox_queued(tmp_path) -> None:
    dispatcher = _dispatcher(tmp_path / "registry", names=("Builder", "Reviewer"))
    recipients = resolve_message_recipients(dispatcher, RecipientSelection(all_running=True)).recipients
    by_session = {item.native_session_id: item for item in recipients}
    assert set(by_session) == {"conversation-1", "conversation-2"}
    store = MessageStore(dispatcher.home_dir)
    first = store.enqueue("first private message", [by_session["conversation-1"]])
    second = store.enqueue("second private message", [by_session["conversation-2"]])

    code, output, diagnostic = _run(dispatcher.home_dir, dispatcher, "conversation-2")

    assert code == 0
    assert output == {"injectSteps": [{"userMessage": "second private message"}]}
    assert diagnostic == ""
    assert store.get_message(first.message_id).recipients[0].status is DeliveryStatus.QUEUED
    assert store.get_message(second.message_id).recipients[0].status is DeliveryStatus.UNCERTAIN


def test_unmanaged_and_ambiguous_conversations_fail_closed(tmp_path) -> None:
    dispatcher = _dispatcher(tmp_path / "registry", names=("Builder", "Reviewer"))
    recipients = resolve_message_recipients(dispatcher, RecipientSelection(all_running=True)).recipients
    store = MessageStore(dispatcher.home_dir)
    message = store.enqueue("private", recipients)
    other = _add_agy_agent(dispatcher, name="Duplicate", conversation_id="conversation-1")
    _bind_exact_runtime(dispatcher, ("conversation-1", "conversation-2"))

    code, output, diagnostic = _run(dispatcher.home_dir, dispatcher, "conversation-1")

    assert code == 0
    assert output == {}
    assert "private" not in diagnostic
    assert store.get_message(message.message_id).recipients[0].status is DeliveryStatus.QUEUED
    assert other["slot_id"]
    assert _run(dispatcher.home_dir, dispatcher, "unmanaged-conversation")[1] == {}


def test_stale_activation_is_rejected_before_claim(tmp_path) -> None:
    dispatcher = _dispatcher(tmp_path / "registry")
    recipient = resolve_message_recipients(dispatcher, RecipientSelection(gui="AGY hook tests")).recipients[0]
    store = MessageStore(dispatcher.home_dir)
    message = store.enqueue("private", [recipient])
    dispatcher.attach_session(
        gui="AGY hook tests", name="Builder", provider="agy", session_id="conversation-new", apply=True,
    )

    code, output, diagnostic = _run(dispatcher.home_dir, dispatcher, "conversation-1")

    assert code == 0
    assert output == {}
    assert "private" not in diagnostic
    assert store.get_message(message.message_id).recipients[0].status is DeliveryStatus.QUEUED
    assert store.list_attempts(message.recipients[0].recipient_id) == []


def test_concurrent_hook_invocations_claim_and_emit_at_most_once(tmp_path, monkeypatch) -> None:
    home_dir = tmp_path / "registry"
    dispatcher = _dispatcher(home_dir)
    recipient = resolve_message_recipients(dispatcher, RecipientSelection(gui="AGY hook tests")).recipients[0]
    exact_key = (recipient.provider, recipient.environment_id, recipient.native_session_id)
    exact_observation = dispatcher.observe_runtime_sessions([exact_key])[exact_key]
    monkeypatch.setattr(
        DispatcherService,
        "observe_runtime_sessions",
        lambda _self, requests: {key: exact_observation for key in requests if key == exact_key},
    )
    monkeypatch.setattr(
        DispatcherService,
        "observe_runtime_session",
        lambda _self, provider, environment_id, session_id: (
            exact_observation if (provider, environment_id, session_id) == exact_key else None
        ),
    )
    store = MessageStore(home_dir)
    message = store.enqueue("one-time private message", [recipient])
    monkeypatch.setattr(
        MessageStore,
        "claim_recipient",
        lambda *_args, **_kwargs: pytest.fail("queued_deliveries_for_slot already claims the returned delivery"),
    )

    def invoke() -> tuple[int, dict[str, object], str]:
        return _run(home_dir, dispatcher, "conversation-1")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: invoke(), range(2)))

    outputs = [output for code, output, _diagnostic in results if code == 0]
    assert outputs.count({"injectSteps": [{"userMessage": "one-time private message"}]}) == 1
    assert outputs.count({}) == 1
    assert all("one-time private message" not in diagnostic for _code, _output, diagnostic in results)
    assert store.get_message(message.message_id).recipients[0].status is DeliveryStatus.UNCERTAIN
    assert len(store.list_attempts(message.recipients[0].recipient_id)) == 1


def test_empty_queue_and_repeated_invocation_return_empty_schema_without_retry(tmp_path) -> None:
    dispatcher = _dispatcher(tmp_path / "registry")
    recipient = resolve_message_recipients(dispatcher, RecipientSelection(gui="AGY hook tests")).recipients[0]
    store = MessageStore(dispatcher.home_dir)
    message = store.enqueue("never duplicate", [recipient])

    first = _run(dispatcher.home_dir, dispatcher, "conversation-1")
    second = _run(dispatcher.home_dir, dispatcher, "conversation-1")
    empty = _run(dispatcher.home_dir, dispatcher, "conversation-1")

    assert first[1] == {"injectSteps": [{"userMessage": "never duplicate"}]}
    assert second[1] == empty[1] == {}
    assert store.get_message(message.message_id).recipients[0].status is DeliveryStatus.UNCERTAIN
    assert len(store.list_attempts(message.recipients[0].recipient_id)) == 1


def test_expired_claim_is_released_without_injection(tmp_path, monkeypatch) -> None:
    dispatcher = _dispatcher(tmp_path / "registry")
    recipient = resolve_message_recipients(dispatcher, RecipientSelection(gui="AGY hook tests")).recipients[0]
    store = MessageStore(dispatcher.home_dir)
    message = store.enqueue("do not inject expired claim", [recipient])
    original = MessageStore.queued_deliveries_for_slot

    def expire_claim(self, *args, **kwargs):
        deliveries = original(self, *args, **kwargs)
        return tuple(replace(item, claim_expires_at=datetime.now(UTC) - timedelta(seconds=1)) for item in deliveries)

    monkeypatch.setattr(MessageStore, "queued_deliveries_for_slot", expire_claim)

    code, output, diagnostic = _run(dispatcher.home_dir, dispatcher, "conversation-1")

    assert code == 0
    assert output == {}
    assert "do not inject expired claim" not in diagnostic
    assert store.get_message(message.message_id).recipients[0].status is DeliveryStatus.QUEUED


def test_invalid_hook_payload_is_silent_on_stdout_and_redacted_on_stderr(tmp_path) -> None:
    private_input = json.dumps(
        {
            "hookEventName": "PreInvocation",
            "conversationId": "secret-conversation",
            "invocationNum": 1,
            "initialNumSteps": 2,
            "lastUserInput": "secret transcript text",
        }
    )
    output = io.StringIO()
    diagnostic = io.StringIO()
    called = False

    def forbidden_dispatcher_factory(_home):
        nonlocal called
        called = True
        raise AssertionError("invalid input must not inspect the registry")

    code = run_stdio_hook(
        io.StringIO(private_input.replace("PreInvocation", "NotAnEvent")),
        output,
        diagnostic,
        home_dir=tmp_path / "registry",
        dispatcher_factory=forbidden_dispatcher_factory,
    )

    assert code == 0
    assert output.getvalue() == "{}\n"
    assert "secret-conversation" not in diagnostic.getvalue()
    assert "secret transcript text" not in diagnostic.getvalue()
    assert not called


def test_hook_parser_command_is_standalone_and_not_installing_configuration() -> None:
    from agent_continuity.dispatcher_cli import build_parser

    args = build_parser().parse_args(["agy-preinvocation-hook"])
    assert args.command == "agy-preinvocation-hook"


def test_cli_hook_entrypoint_emits_only_provider_control_json(tmp_path, monkeypatch) -> None:
    from agent_continuity import dispatcher_cli

    home_dir = tmp_path / "registry"
    dispatcher = _dispatcher(home_dir)
    recipient = resolve_message_recipients(dispatcher, RecipientSelection(gui="AGY hook tests")).recipients[0]
    exact_key = (recipient.provider, recipient.environment_id, recipient.native_session_id)
    exact_observation = dispatcher.observe_runtime_sessions([exact_key])[exact_key]
    monkeypatch.setattr(
        DispatcherService,
        "observe_runtime_sessions",
        lambda _self, requests: {key: exact_observation for key in requests if key == exact_key},
    )
    monkeypatch.setattr(
        DispatcherService,
        "observe_runtime_session",
        lambda _self, provider, environment_id, session_id: (
            exact_observation if (provider, environment_id, session_id) == exact_key else None
        ),
    )
    MessageStore(home_dir).enqueue("cli private update", [recipient])
    stdin = io.StringIO(_payload("conversation-1"))
    stdout = io.StringIO()
    stderr = io.StringIO()
    monkeypatch.setattr(dispatcher_cli.sys, "stdin", stdin)
    monkeypatch.setattr(dispatcher_cli.sys, "stdout", stdout)
    monkeypatch.setattr(dispatcher_cli.sys, "stderr", stderr)

    started = perf_counter()
    code = dispatcher_cli.main(["--home", str(home_dir), "agy-preinvocation-hook"])
    elapsed_seconds = perf_counter() - started
    (tmp_path / "agy-hook-latency.json").write_text(
        json.dumps({"elapsed_seconds": elapsed_seconds, "provider_process_spawn_included": False}),
        encoding="utf-8",
    )

    assert code == 0, f"stdout={stdout.getvalue()!r}, stderr={stderr.getvalue()!r}, code={code}"
    assert elapsed_seconds < 30, "guarded exact-session handler exceeded the documented 30-second hook budget"
    assert json.loads(stdout.getvalue()) == {"injectSteps": [{"userMessage": "cli private update"}]}, (
        f"stdout={stdout.getvalue()!r}, stderr={stderr.getvalue()!r}, code={code}"
    )
    assert stderr.getvalue() == ""
