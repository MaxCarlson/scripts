"""CLI previews and inbox mutations never leak or prematurely read message text."""

from __future__ import annotations

from io import StringIO
from types import SimpleNamespace

from agent_continuity.dispatcher_cli import build_parser, dispatch
from agent_continuity.messaging import MessageStore, RecipientSnapshot
from agent_continuity.messaging_cli import handle_messaging_command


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
