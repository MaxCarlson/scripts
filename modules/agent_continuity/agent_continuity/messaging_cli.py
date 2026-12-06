"""Preview-first LLMD inbox command-line integration."""

from __future__ import annotations

import argparse
import json
from argparse import ArgumentParser, _SubParsersAction
from pathlib import Path
from typing import Any, TextIO

from .messaging import MAX_BODY_BYTES, MessageStore, RecipientSelection, resolve_message_recipients
from .messaging_transports import PROVIDER_CAPABILITIES


def register_messaging_subcommands(subparsers: _SubParsersAction) -> None:
    send = subparsers.add_parser("send", help="Preview or queue a message for exact running managed sessions.")
    _common(send)
    targets = send.add_mutually_exclusive_group(required=True)
    targets.add_argument("-g", "--gui", help="Select all eligible managed sessions in one GUI.")
    targets.add_argument("-G", "--all-running", action="store_true", help="Snapshot all eligible managed sessions.")
    send.add_argument("-n", "--agent", help="Narrow a GUI target to exact slot name, number, or slot ID.")
    content = send.add_mutually_exclusive_group(required=True)
    content.add_argument("-M", "--message", help="Inline message text (read only with --apply).")
    content.add_argument("-F", "--message-file", help="UTF-8 message file (read only with --apply).")
    content.add_argument("-Q", "--clipboard-message", action="store_true", help="Read message text from clipboard (read only with --apply).")
    send.add_argument("-t", "--ttl", type=int, default=3600, help="Message lifetime in seconds (1–604800).")
    send.add_argument("-D", "--dedupe-key", help="Optional caller key for idempotent enqueue.")
    _apply_preview(send)

    messages = subparsers.add_parser("messages", help="List, show, or cancel inbox messages.")
    _common(messages)
    messages.add_argument("action", nargs="?", choices=("list", "show", "cancel"), default="list")
    messages.add_argument("message_id", nargs="?")
    messages.add_argument("-N", "--count", type=int, default=100, help="Maximum inbox rows to list (1–1000).")
    _apply_preview(messages)


def _common(parser: ArgumentParser) -> None:
    parser.add_argument("-H", "--home", default=argparse.SUPPRESS, help="Override the shared LLMD registry directory.")
    parser.add_argument("-j", "--json", dest="json_output", action="store_true", help="Output JSON.")


def _apply_preview(parser: ArgumentParser) -> None:
    parser.add_argument("-d", "--dry-run", action="store_true", help="Preview without queuing or cancelling.")
    parser.add_argument("-a", "--apply", action="store_true", help="Authorize the requested inbox change.")


def _emit(result: dict[str, Any], *, as_json: bool, stream: TextIO) -> None:
    if as_json:
        print(json.dumps(result, sort_keys=True, ensure_ascii=False), file=stream)
        return
    if result["action"] == "send":
        print(f"{result['status']}: {len(result['recipients'])} exact recipient(s)", file=stream)
        for recipient in result["recipients"]:
            print(
                f"  {recipient['gui']} / {recipient['agent']} #{recipient['agent_number']} "
                f"({recipient['provider']}): {recipient['capability']}", file=stream,
            )
        for excluded in result["excluded"]:
            print(f"  excluded {excluded['agent'] or excluded['slot_id']}: {excluded['reason']}", file=stream)
    elif result["action"] == "messages-list":
        print(f"{len(result['messages'])} message(s)", file=stream)
        for message in result["messages"]:
            print(f"  {message['message_id']} {message['status']} {message['recipient_count']} recipient(s)", file=stream)
    elif result["action"] == "messages-show":
        print(f"{result['message_id']} ({result['status']})", file=stream)
        print(result["body"], file=stream)
    else:
        print(f"{result['status']}: {result['message_id']}", file=stream)


def handle_messaging_command(args: Any, dispatcher: Any, *, stream: TextIO) -> int:
    as_json = bool(getattr(args, "json_output", False))
    apply = bool(getattr(args, "apply", False))
    if getattr(args, "dry_run", False) and apply:
        raise ValueError("Choose either --dry-run or --apply.")
    if args.command == "send":
        if args.agent and not args.gui:
            raise ValueError("--agent requires a GUI-scoped --gui target.")
        if not 1 <= args.ttl <= 7 * 24 * 60 * 60:
            raise ValueError("Message TTL must be from 1 to 604800 seconds.")
        if args.dedupe_key is not None and (not args.dedupe_key.strip() or len(args.dedupe_key) > 128):
            raise ValueError("Dedupe key must contain 1–128 characters.")
        selection = RecipientSelection(gui=args.gui, agent=args.agent, all_running=bool(args.all_running))
        resolution = resolve_message_recipients(dispatcher, selection)
        recipients = [
            {
                "gui": recipient.gui_alias,
                "agent": recipient.agent_name,
                "agent_number": recipient.agent_number,
                "provider": recipient.provider,
                "capability": PROVIDER_CAPABILITIES[recipient.provider].code,
            }
            for recipient in resolution.recipients
        ]
        status = "preview"
        message_id = None
        if apply:
            body = _read_message_source(args)
            if len(body.encode("utf-8")) > MAX_BODY_BYTES:
                raise ValueError(f"Message exceeds the {MAX_BODY_BYTES}-byte UTF-8 limit.")
            from .dispatcher import _mutation_lock

            with _mutation_lock(dispatcher.home_dir):
                current_resolution = resolve_message_recipients(dispatcher, selection)
                if _recipient_identities(current_resolution.recipients) != _recipient_identities(resolution.recipients):
                    raise ValueError("Recipient identities changed after preview; no message was queued.")
                if not current_resolution.recipients:
                    raise ValueError("No exact running managed recipients were eligible; no message was queued.")
                message = MessageStore(dispatcher.home_dir).enqueue(
                    body, current_resolution.recipients, ttl_seconds=args.ttl, idempotency_key=args.dedupe_key,
                )
            status = "queued"
            message_id = message.message_id
        _emit(
            {
                "action": "send", "status": status, "message_id": message_id,
                "ttl_seconds": args.ttl, "recipients": recipients,
                "excluded": [dict(row) for row in resolution.excluded],
                "message_content": "redacted",
                "delivery": "queued only; no provider transport was invoked",
            },
            as_json=as_json,
            stream=stream,
        )
        return 0

    action = args.action
    if action == "list":
        database_path = Path(dispatcher.home_dir) / "messages.sqlite3"
        messages = _existing_store(database_path).list_messages(limit=args.count) if database_path.exists() else []
        _emit(
            {
                "action": "messages-list",
                "messages": [
                    {
                        "message_id": message.message_id,
                        "status": _aggregate_status(message),
                        "recipient_count": len(message.recipients),
                        "content_sha256": message.content_sha256,
                        "created_at": message.created_at.isoformat(),
                        "expires_at": message.expires_at.isoformat(),
                        "message_content": "redacted",
                    }
                    for message in messages
                ],
            }, as_json=as_json, stream=stream,
        )
        return 0
    if not args.message_id:
        raise ValueError(f"messages {action} requires a message ID.")
    database_path = Path(dispatcher.home_dir) / "messages.sqlite3"
    if not database_path.exists():
        raise KeyError("Message not found.")
    store = _existing_store(database_path)
    message = store.get_message(args.message_id, include_body=(action == "show"))
    if action == "show":
        _emit(
            {
                "action": "messages-show", "message_id": message.message_id,
                "status": _aggregate_status(message), "body": message.body,
                "recipients": [
                    {"gui": item.snapshot.gui_alias, "agent": item.snapshot.agent_name,
                     "agent_number": item.snapshot.agent_number, "provider": item.snapshot.provider,
                     "status": item.status.value}
                    for item in message.recipients
                ],
            }, as_json=as_json, stream=stream,
        )
        return 0
    queued_count = sum(item.status.value == "queued" for item in message.recipients)
    cancelled_count = 0
    status = "preview"
    if apply:
        cancelled = store.cancel_message(message.message_id)
        cancelled_count = sum(item.status.value == "cancelled" for item in cancelled.recipients)
        status = "cancelled"
    _emit(
        {"action": "messages-cancel", "status": status, "message_id": message.message_id,
         "queued_recipients": queued_count, "cancelled_recipients": cancelled_count,
         "delivering_unchanged": True},
        as_json=as_json, stream=stream,
    )
    return 0


def _read_message_source(args: Any) -> str:
    from .dispatcher_cli import _read_launch_prompt

    prompt_path = Path(args.message_file) if args.message_file else None
    return _read_launch_prompt(
        prompt=args.message,
        prompt_file=prompt_path,
        clipboard=bool(args.clipboard_message),
    )


def _aggregate_status(message: Any) -> str:
    statuses = {recipient.status.value for recipient in message.recipients}
    return statuses.pop() if len(statuses) == 1 else "partial"


def _recipient_identities(recipients: Any) -> tuple[tuple[object, ...], ...]:
    return tuple(
        (
            row.gui_id, row.slot_id, row.agent_name, row.agent_number, row.environment_id,
            row.runtime_kind, row.provider, row.native_session_id, row.terminal_session_id,
            row.terminal_launch_id, row.provider_process_pid, row.provider_process_started_ns,
              row.provider_process_precision_ns, row.activation_id, row.activation_sequence,
        )
        for row in recipients
    )


def _existing_store(database_path: Path) -> MessageStore:
    """Open an existing inbox without creating it as a side effect of preview/list."""
    store = object.__new__(MessageStore)
    store.database_path = database_path
    store.home_dir = database_path.parent
    return store
