"""CLI previews and inbox mutations never leak or prematurely read message text."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime
from io import StringIO
from types import SimpleNamespace

import pytest

from agent_continuity.dispatcher import DispatcherService
from agent_continuity.dispatcher_cli import build_parser, dispatch
from agent_continuity.messaging import MessageStore, RecipientSnapshot, TransportOutcome
from agent_continuity.messaging_cli import handle_messaging_command
from agent_continuity.messaging_transports import DeliveryReceipt, GuardedTransport, deliver_one
from agent_continuity.runtime_discovery import EvidenceAvailability, MatchStatus, ProcessIdentity, ProcessLiveness


def _recipient() -> RecipientSnapshot:
    return RecipientSnapshot(
        gui_id="gui-1", gui_alias="Research", slot_id="slot-1", agent_name="builder", agent_number=1,
        environment_id="env-1", runtime_kind="windows", provider="codex", native_session_id="thread-1",
        terminal_session_id="terminal-1", terminal_launch_id="launch-1", provider_process_pid=123,
        provider_process_started_ns=456, provider_process_precision_ns=0,
        activation_id="activation-1", activation_sequence=1,
        observed_at="2026-12-01T18:00:00Z",
    )


def test_send_preview_does_not_read_or_print_message_file(tmp_path, monkeypatch) -> None:
    import agent_continuity.messaging_cli as messaging_cli

    missing = tmp_path / "must-not-be-opened.txt"
    monkeypatch.setattr(
        messaging_cli, "resolve_message_recipients",
        lambda _dispatcher, _selection: SimpleNamespace(recipients=(_recipient(),), excluded=()),
    )
    parser = build_parser()
    args = parser.parse_args(["-H", str(tmp_path / "disposable-home"), "send", "-g", "Research", "-F", str(missing), "-j"])
    output = StringIO()

    assert dispatch(args, parser, input_stream=StringIO(), output_stream=output) == 0

    assert not missing.exists()
    assert "preview" in output.getvalue()
    assert "Research" in output.getvalue()
    assert "must-not-be-opened" not in output.getvalue()
    assert "message_content" in output.getvalue()
    assert "delivery" in output.getvalue()
    assert not (tmp_path / "disposable-home" / "messages.sqlite3").exists()


def test_send_apply_queues_content_once_but_never_invokes_transport(tmp_path, monkeypatch) -> None:
    import agent_continuity.dispatcher_cli as dispatcher_cli
    import agent_continuity.messaging_cli as messaging_cli

    home = tmp_path / "llmd"
    dispatcher = SimpleNamespace(home_dir=home)
    monkeypatch.setattr(dispatcher_cli, "DispatcherService", lambda **_kwargs: dispatcher)
    monkeypatch.setattr(
        messaging_cli, "resolve_message_recipients",
        lambda _dispatcher, _selection: SimpleNamespace(recipients=(_recipient(),), excluded=()),
    )
    parser = build_parser()
    output = StringIO()
    body = "line one\nΩ line two"
    args = parser.parse_args(["-H", str(home), "send", "-g", "Research", "-M", body, "-a", "-j"])

    assert dispatch(args, parser, input_stream=StringIO(), output_stream=output) == 0

    assert body not in output.getvalue()
    messages = MessageStore(home).list_messages()
    assert len(messages) == 1
    assert messages[0].body is None
    assert MessageStore(home).get_message(messages[0].message_id).body == body
    assert "queued only" in output.getvalue()


def test_send_apply_rejects_activation_change_after_preview(tmp_path, monkeypatch) -> None:
    import agent_continuity.messaging_cli as messaging_cli

    dispatcher = SimpleNamespace(home_dir=tmp_path / "llmd")
    original = _recipient()
    changed = replace(original, activation_id="activation-2", activation_sequence=2)
    resolutions = iter((original, changed))
    monkeypatch.setattr(
        messaging_cli,
        "resolve_message_recipients",
        lambda _dispatcher, _selection: SimpleNamespace(recipients=(next(resolutions),), excluded=()),
    )
    args = build_parser().parse_args(["send", "-g", "Research", "-M", "payload", "-a"])

    with pytest.raises(ValueError, match="identities changed after preview"):
        handle_messaging_command(args, dispatcher, stream=StringIO())

    assert not (dispatcher.home_dir / "messages.sqlite3").exists()


def test_cli_queues_actual_managed_recipient_for_guarded_delivery(tmp_path, monkeypatch) -> None:
    import agent_continuity.dispatcher_cli as dispatcher_cli

    home = tmp_path / "llmd-home"
    dispatcher = DispatcherService(home_dir=home)
    dispatcher.create_gui("Research", apply=True)
    dispatcher.create_slot(gui="Research", name="builder", apply=True)
    dispatcher.attach_session(gui="Research", name="builder", provider="codex", session_id="thread-cli", apply=True)
    slot = dispatcher.get_slot(gui="Research", name="builder")
    activation = slot["current"]
    dispatcher.record_terminal_launch(
        {
            "launch_id": "cli-launch",
            "terminal_session_id": str(uuid.uuid4()),
            "slot_id": slot["slot_id"],
            "slot_name": "builder",
            "gui_id": slot["gui_id"],
            "gui_alias": "Research",
            "provider": "codex",
            "native_session_id": "thread-cli",
            "environment_id": activation["environment_id"],
            "launch_started_at": datetime.now(UTC).isoformat(),
            "status": "running",
        }
    )
    observation = SimpleNamespace(
        captured_at=datetime.now(UTC),
        process_liveness=ProcessLiveness.RUNNING,
        process_session_match=MatchStatus.EXACT,
        process_availability=EvidenceAvailability.COMPLETE,
        identity_conflict=False,
        evidence_conflict=False,
        management=None,
        processes=(SimpleNamespace(identity=ProcessIdentity(808, 123456, 0)),),
    )
    dispatcher.observe_runtime_sessions = lambda requests: {key: observation for key in requests}
    dispatcher.observe_runtime_session = lambda *_args, **_kwargs: observation
    monkeypatch.setattr(dispatcher_cli, "DispatcherService", lambda **_kwargs: dispatcher)
    parser = build_parser()
    args = parser.parse_args(["-H", str(home), "send", "-g", "Research", "-M", "guarded CLI delivery", "-a"])
    output = StringIO()

    assert dispatch(args, parser, input_stream=StringIO(), output_stream=output) == 0
    queued = MessageStore(home).list_messages()[0]
    target = queued.recipients[0]
    assert target.snapshot.activation_id == activation["activation_id"]

    transport = GuardedTransport(DeliveryReceipt(outcome="delivered", detail="simulated provider acceptance"))
    result = deliver_one(
        MessageStore(home), dispatcher, queued.message_id, target.recipient_id, transport
    )

    assert result is not None and result.outcome.value == "delivered"
    assert len(transport.calls) == 1
    assert "queued: 1 exact recipient(s)" in output.getvalue()


def test_cli_single_gui_global_snapshots_and_partial_guarded_delivery(tmp_path, monkeypatch) -> None:
    import agent_continuity.dispatcher_cli as dispatcher_cli

    home = tmp_path / "llmd-home"
    dispatcher = DispatcherService(home_dir=home)
    entries = (("Research", "builder"), ("Research", "reviewer"), ("Operations", "solver"))
    observations = {}
    expected_slots = {}
    launch_ids = {}
    working_directories = {}
    for index, (gui, name) in enumerate(entries, start=1):
        dispatcher.create_gui(gui, apply=True)
        dispatcher.create_slot(gui=gui, name=name, apply=True)
        session_id = f"thread-{name}"
        dispatcher.attach_session(gui=gui, name=name, provider="codex", session_id=session_id, apply=True)
        slot = dispatcher.get_slot(gui=gui, name=name)
        activation = slot["current"]
        slot_id = slot["slot_id"]
        expected_slots[(gui, name)] = slot_id
        launch_id = f"launch-{name}"
        working_directory = str(tmp_path / f"workspace-{name}")
        launch_ids[(gui, name)] = launch_id
        working_directories[(gui, name)] = working_directory
        dispatcher.record_terminal_launch(
            {
                "launch_id": launch_id,
                "terminal_session_id": str(uuid.uuid4()),
                "slot_id": slot_id,
                "slot_name": name,
                "gui_id": slot["gui_id"],
                "gui_alias": gui,
                "provider": "codex",
                "native_session_id": session_id,
                "environment_id": activation["environment_id"],
                "launch_started_at": datetime.now(UTC).isoformat(),
                "status": "running",
                "effective_cwd": working_directory,
                "git_repository": str(tmp_path / "repository"),
                "git_worktree": working_directory,
                "git_branch": f"branch-{name}",
            }
        )
        key = ("codex", activation["environment_id"], session_id)
        observations[key] = SimpleNamespace(
            captured_at=datetime.now(UTC),
            process_liveness=ProcessLiveness.RUNNING,
            process_session_match=MatchStatus.EXACT,
            process_availability=EvidenceAvailability.COMPLETE,
            identity_conflict=False,
            evidence_conflict=False,
            management=None,
            processes=(SimpleNamespace(identity=ProcessIdentity(800 + index, 123456 + index, 0)),),
        )
    dispatcher.observe_runtime_sessions = lambda requests: {key: observations[key] for key in requests if key in observations}
    dispatcher.observe_runtime_session = lambda provider, environment, session: observations.get((provider, environment, session))
    monkeypatch.setattr(dispatcher_cli, "DispatcherService", lambda **_kwargs: dispatcher)

    parser = build_parser()
    invocations = (
        (["-g", "Research", "-n", "builder"], {expected_slots[("Research", "builder")]}),
        (["-g", "Research"], {expected_slots[("Research", "builder")], expected_slots[("Research", "reviewer")]}),
        (["-G"], set(expected_slots.values())),
    )
    queued = []
    previous_ids: set[str] = set()
    for index, (target_args, expected) in enumerate(invocations, start=1):
        args = parser.parse_args(["-H", str(home), "send", *target_args, "-M", f"message-{index}", "-a"])
        output = StringIO()
        assert dispatch(args, parser, input_stream=StringIO(), output_stream=output) == 0
        new_items = [item for item in MessageStore(home).list_messages() if item.message_id not in previous_ids]
        assert len(new_items) == 1
        item = new_items[0]
        previous_ids.add(item.message_id)
        queued.append(item)
        assert {recipient.snapshot.slot_id for recipient in item.recipients} == expected
        for recipient in item.recipients:
            identity = (recipient.snapshot.gui_alias, recipient.snapshot.agent_name)
            launch = dispatcher.latest_terminal_launch_for_identity(
                slot_id=recipient.snapshot.slot_id,
                provider=recipient.snapshot.provider,
                environment_id=recipient.snapshot.environment_id,
                native_session_id=recipient.snapshot.native_session_id,
            )
            assert launch is not None and launch["launch_id"] == recipient.snapshot.terminal_launch_id
            assert launch["launch_id"] == launch_ids[identity]
            assert launch["effective_cwd"] == working_directories[identity]
        assert f"queued: {len(expected)} exact recipient(s)" in output.getvalue()

    global_message = queued[-1]
    store = MessageStore(home)
    global_recipients = global_message.recipients
    delivered = deliver_one(
        store,
        dispatcher,
        global_message.message_id,
        global_recipients[0].recipient_id,
        GuardedTransport(DeliveryReceipt(TransportOutcome.DELIVERED, "guarded_acceptance")),
    )
    failed = deliver_one(
        store,
        dispatcher,
        global_message.message_id,
        global_recipients[1].recipient_id,
        GuardedTransport(DeliveryReceipt(TransportOutcome.FAILED, "guarded_rejection")),
    )

    statuses = [recipient.status.value for recipient in store.get_message(global_message.message_id).recipients]
    assert delivered is not None and delivered.outcome is TransportOutcome.DELIVERED
    assert failed is not None and failed.outcome is TransportOutcome.FAILED
    assert statuses == ["delivered", "failed", "queued"]


def test_messages_list_redacts_body_show_is_explicit_and_cancel_defaults_to_preview(tmp_path) -> None:
    home = tmp_path / "llmd"
    store = MessageStore(home)
    queued = store.enqueue("do not show in list", [_recipient()])
    dispatcher = SimpleNamespace(home_dir=home)

    listing = StringIO()
    handle_messaging_command(
        SimpleNamespace(command="messages", action="list", count=100, apply=False, dry_run=False,
                         json_output=True), dispatcher, stream=listing,
    )
    assert "do not show in list" not in listing.getvalue()
    assert queued.message_id in listing.getvalue()

    preview = StringIO()
    handle_messaging_command(
        SimpleNamespace(command="messages", action="cancel", message_id=queued.message_id,
                         apply=False, dry_run=False, json_output=True), dispatcher, stream=preview,
    )
    assert '"status": "preview"' in preview.getvalue()
    assert store.get_message(queued.message_id).recipients[0].status.value == "queued"

    shown = StringIO()
    handle_messaging_command(
        SimpleNamespace(command="messages", action="show", message_id=queued.message_id,
                         apply=False, dry_run=False, json_output=True), dispatcher, stream=shown,
    )
    assert "do not show in list" in shown.getvalue()

    cancelled = StringIO()
    handle_messaging_command(
        SimpleNamespace(command="messages", action="cancel", message_id=queued.message_id,
                         apply=True, dry_run=False, json_output=True), dispatcher, stream=cancelled,
    )
    assert '"status": "cancelled"' in cancelled.getvalue()
    assert store.get_message(queued.message_id).recipients[0].status.value == "cancelled"


def test_parser_exposes_target_content_and_apply_short_aliases() -> None:
    parser = build_parser()
    parsed = parser.parse_args(["send", "-G", "-M", "text", "-a"])
    assert parsed.all_running is True
    assert parsed.message == "text"
    assert parsed.apply is True
