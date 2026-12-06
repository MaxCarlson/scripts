"""Standalone AGY PreInvocation adapter for the LLMD-65 message store."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from .dispatcher import DispatcherService
from .messaging import RecipientSelection, RecipientSnapshot, resolve_message_recipients
from .messaging_transports import AgyInjectionResult, consume_agy_preinvocation

MAX_HOOK_INPUT_BYTES = 64 * 1024
MAX_CONVERSATION_ID_LENGTH = 256


class HookInputError(ValueError):
    """The provider hook payload is malformed or not a PreInvocation event."""


@dataclass(frozen=True, slots=True)
class PreInvocationContext:
    conversation_id: str


def parse_preinvocation_payload(payload: str | bytes) -> PreInvocationContext:
    """Parse only bounded identity fields; prompt, transcript, and paths are ignored."""
    if isinstance(payload, bytes):
        if len(payload) > MAX_HOOK_INPUT_BYTES:
            raise HookInputError("payload_too_large")
        try:
            text = payload.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise HookInputError("payload_not_utf8") from exc
    elif isinstance(payload, str):
        try:
            encoded = payload.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise HookInputError("payload_not_utf8") from exc
        if len(encoded) > MAX_HOOK_INPUT_BYTES:
            raise HookInputError("payload_too_large")
        text = payload
    else:
        raise HookInputError("payload_not_text")

    def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise HookInputError("payload_duplicate_key")
            result[key] = value
        return result

    try:
        value = json.loads(text, object_pairs_hook=unique_object)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise HookInputError("payload_invalid_json") from exc
    if not isinstance(value, dict):
        raise HookInputError("payload_not_object")
    if value.get("hookEventName") != "PreInvocation":
        raise HookInputError("event_not_preinvocation")
    for field in ("invocationNum", "initialNumSteps"):
        number = value.get(field)
        if isinstance(number, bool) or not isinstance(number, int) or number < 0:
            raise HookInputError("invocation_metadata_invalid")
    conversation_id = value.get("conversationId")
    if (
        not isinstance(conversation_id, str)
        or not conversation_id
        or not conversation_id.strip()
        or conversation_id != conversation_id.strip()
        or len(conversation_id) > MAX_CONVERSATION_ID_LENGTH
    ):
        raise HookInputError("conversation_identity_missing")
    return PreInvocationContext(conversation_id=conversation_id)


def resolve_agy_recipient(
    dispatcher: DispatcherService,
    conversation_id: str,
) -> RecipientSnapshot | None:
    """Resolve one exact current AGY conversation to its LLMD-owned snapshot."""
    if not isinstance(dispatcher, DispatcherService):
        raise TypeError("AGY hook recipient resolution requires a DispatcherService.")
    if not isinstance(conversation_id, str) or not conversation_id:
        return None

    dispatcher._sync()
    matches: list[tuple[dict[str, object], dict[str, object]]] = []
    for gui in dispatcher.list_guis(active_only=False):
        for slot in dispatcher.list_slots(gui=str(gui["gui_id"]), active_only=False):
            if slot.get("current_provider") == "agy" and slot.get("current_session_id") == conversation_id:
                matches.append((gui, slot))
    if len(matches) != 1:
        return None

    gui, slot = matches[0]
    if (
        gui.get("status") != "active"
        or slot.get("state") != "active"
        or slot.get("pending_launch_id")
        or slot.get("current_environment_id") is None
    ):
        return None

    resolution = resolve_message_recipients(
        dispatcher,
        RecipientSelection(gui=str(gui["gui_id"]), agent=str(slot["slot_id"])),
    )
    if len(resolution.recipients) != 1:
        return None
    recipient = resolution.recipients[0]
    if (
        recipient.provider != "agy"
        or recipient.slot_id != slot["slot_id"]
        or recipient.gui_id != gui["gui_id"]
        or recipient.native_session_id != conversation_id
    ):
        return None
    return recipient


def consume_preinvocation(
    dispatcher: DispatcherService,
    conversation_id: str,
) -> AgyInjectionResult | None:
    """Consume at most one item for an exact native conversation, failing closed."""
    recipient = resolve_agy_recipient(dispatcher, conversation_id)
    if recipient is None:
        return None
    from .messaging import MessageStore

    return consume_agy_preinvocation(MessageStore(dispatcher.home_dir), dispatcher, recipient)


def _read_bounded_payload(stream: TextIO) -> str | bytes:
    value = stream.read(MAX_HOOK_INPUT_BYTES + 1)
    if isinstance(value, str):
        try:
            byte_count = len(value.encode("utf-8", errors="strict"))
        except UnicodeEncodeError as exc:
            raise HookInputError("payload_not_utf8") from exc
        if byte_count > MAX_HOOK_INPUT_BYTES:
            raise HookInputError("payload_too_large")
    elif isinstance(value, bytes):
        if len(value) > MAX_HOOK_INPUT_BYTES:
            raise HookInputError("payload_too_large")
    else:
        raise HookInputError("payload_not_text")
    return value


def run_stdio_hook(
    input_stream: TextIO,
    output_stream: TextIO,
    diagnostic_stream: TextIO,
    *,
    home_dir: Path | str | None = None,
    dispatcher_factory: Callable[[Path | str | None], DispatcherService] | None = None,
) -> int:
    """Run the Antigravity stdin/stdout hook without logging provider content."""
    output: dict[str, object] = {}
    diagnostic_code: str | None = None
    context: PreInvocationContext | None = None
    try:
        context = parse_preinvocation_payload(_read_bounded_payload(input_stream))
    except HookInputError as exc:
        diagnostic_code = str(exc)
    except Exception:
        diagnostic_code = "input_unavailable"

    if context is not None:
        try:
            factory = dispatcher_factory or (lambda root: DispatcherService(home_dir=root))
            dispatcher = factory(home_dir)
            result = consume_preinvocation(dispatcher, context.conversation_id)
            if result is not None:
                output = result.payload
        except Exception:
            # Provider payloads, message text, paths, and exception details stay out of diagnostics.
            diagnostic_code = "delivery_unavailable"

    if diagnostic_code:
        diagnostic_stream.write(f"llmd agy hook: {diagnostic_code}\n")
    output_stream.write(json.dumps(output, ensure_ascii=True, separators=(",", ":")) + "\n")
    return 0


def main() -> int:
    """Module entrypoint, useful for supervised smoke checks and integration."""
    return run_stdio_hook(sys.stdin, sys.stdout, sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
