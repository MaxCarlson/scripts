"""Translate native provider hooks to exact-slot, privacy-safe LLMD notices."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

from .environment import load_or_create_environment, resolve_home_dir

MAX_NOTIFICATION_PAYLOAD_BYTES = 16_384
MAX_HOOK_STDIN_BYTES = 524_288
DEFAULT_BROKER_URL = "http://127.0.0.1:1236"
DEFAULT_TIMEOUT_SECONDS = 2.0


@dataclass(frozen=True, slots=True)
class AgentLifecycleNotice:
    slot_id: str
    gui_alias: str
    agent_number: int
    agent_name: str
    provider: str
    status: str
    occurred_at: str
    environment_id: str
    native_session_id: str
    activation_id: str
    activation_sequence: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot_id": self.slot_id,
            "gui_alias": self.gui_alias,
            "agent_number": self.agent_number,
            "agent_name": self.agent_name,
            "provider": self.provider,
            "status": self.status,
            "occurred_at": self.occurred_at,
            "environment_id": self.environment_id,
            "native_session_id": self.native_session_id,
            "activation_id": self.activation_id,
            "activation_sequence": self.activation_sequence,
        }


def classify_hook_status(provider: str, payload: dict[str, Any]) -> str | None:
    """Classify only native lifecycle metadata; never inspect prompt or transcript content."""
    provider = provider.strip().lower()
    native_event = str(payload.get("hook_event_name") or payload.get("hookEventName") or "").strip()

    if provider == "codex":
        if native_event == "PermissionRequest":
            return "approval_required"
        if native_event == "PostModelRequest":
            status = str(payload.get("status") or "").lower()
            return "execution_failure" if status == "failed" else None
        if native_event == "Stop":
            return None if payload.get("stop_hook_active") is True else "response_finished"
        if native_event == "SessionEnd":
            return "session_exit"
        if native_event == "UserPromptSubmit":
            return "resumed"
    elif provider == "agy":
        if native_event in {"SessionStart", "PreInvocation"}:
            return "resumed"
        if native_event == "Stop":
            if payload.get("continuationActive") is True or payload.get("fullyIdle") is not True:
                return None
            reason = str(payload.get("terminationReason") or "").lower()
            if reason in {
                "error",
                "failed",
                "execution_error",
                "max_invocations",
                "max_forced_invocations",
                "max_token_budget_exceeded",
            }:
                return "execution_failure"
            if reason == "user_canceled":
                return None
            return "response_finished"
        if native_event == "PostToolUse" and payload.get("error"):
            return "execution_failure"
    elif provider == "claude":
        if native_event == "PermissionRequest":
            return "approval_required"
        if native_event == "Notification":
            kind = str(payload.get("notification_type") or "").lower()
            return (
                "approval_required"
                if kind == "permission_prompt"
                else ("awaiting_input" if kind in {"idle_prompt", "agent_needs_input"} else None)
            )
        if native_event == "StopFailure":
            return "execution_failure"
        if native_event == "Stop":
            if payload.get("stop_hook_active") is True:
                return None
            if payload.get("background_tasks") or payload.get("session_crons"):
                return None
            return "response_finished"
        if native_event == "SessionEnd":
            reason = str(payload.get("reason") or "").lower()
            if reason in {"clear", "resume"}:
                return "resumed"
            if reason in {"logout", "prompt_input_exit", "other"}:
                return "session_exit"
            return None
        if native_event == "UserPromptSubmit":
            return "resumed"
    return None


def resolve_slot_for_native_session(
    provider: str,
    environment_id: str,
    native_session_id: str,
    *,
    home_dir: Path | str | None = None,
) -> dict[str, Any] | None:
    """Read the LLMD projection in read-only mode and require one exact current activation."""
    if not all(isinstance(value, str) and value.strip() for value in (provider, environment_id, native_session_id)):
        return None
    db_path = resolve_home_dir(home_dir) / "index.sqlite"
    if not db_path.is_file():
        return None
    try:
        conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=0.5)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """SELECT s.slot_id, s.name AS agent_name, s.agent_number, g.alias AS gui_alias,
                      a.provider, a.environment_id, a.native_session_id, a.activation_id, a.sequence AS activation_sequence
               FROM agent_slots s
               JOIN dispatcher_gui_conversations g ON g.gui_id = s.gui_id
               JOIN agent_slot_activations a ON a.activation_id = (
                   SELECT cur.activation_id FROM agent_slot_activations cur
                   WHERE cur.slot_id = s.slot_id ORDER BY cur.sequence DESC LIMIT 1
               )
               WHERE s.state = 'active' AND a.provider = ? AND a.environment_id = ? AND a.native_session_id = ?""",
            (provider, environment_id, native_session_id),
        ).fetchall()
        conn.close()
    except sqlite3.Error:
        return None
    if len(rows) != 1 or rows[0]["agent_number"] is None:
        return None
    return dict(rows[0])


def build_lifecycle_notice(
    provider: str,
    payload: dict[str, Any],
    environment_id: str,
    *,
    home_dir: Path | str | None = None,
    now: Callable[[], datetime] | None = None,
) -> AgentLifecycleNotice | None:
    """Resolve and construct a notice without retaining any free-text event fields."""
    provider = provider.strip().lower()
    status = classify_hook_status(provider, payload)
    if status is None:
        return None
    session_key = "conversationId" if provider == "agy" else "session_id"
    native_session_id = payload.get(session_key)
    if not isinstance(native_session_id, str) or not native_session_id.strip():
        return None
    slot = resolve_slot_for_native_session(provider, environment_id, native_session_id, home_dir=home_dir)
    if slot is None:
        return None
    timestamp = (now or (lambda: datetime.now(UTC)))().astimezone(UTC).isoformat().replace("+00:00", "Z")
    return AgentLifecycleNotice(
        slot_id=str(slot["slot_id"]),
        gui_alias=str(slot["gui_alias"]),
        agent_number=int(slot["agent_number"]),
        agent_name=str(slot["agent_name"]),
        provider=provider,
        status=status,
        occurred_at=timestamp,
        environment_id=environment_id,
        native_session_id=native_session_id,
        activation_id=str(slot["activation_id"]),
        activation_sequence=int(slot["activation_sequence"]),
    )


def publish_lifecycle_notice(notice: AgentLifecycleNotice) -> bool:
    """Send only LLMD identity/status metadata to the authenticated local notification broker."""
    payload = json.dumps(notice.to_dict(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(payload) > MAX_NOTIFICATION_PAYLOAD_BYTES:
        return False
    token_path = Path(
        os.environ.get("NOTIFICATIONS_TOKEN_FILE", "~/.scripts/notifications/secrets/broker-token")
    ).expanduser()
    token = os.environ.get("NOTIFICATIONS_TOKEN", "").strip()
    if not token and token_path.is_file():
        try:
            token = token_path.read_text(encoding="utf-8").strip()
        except OSError:
            return False
    if not token:
        return False
    url = os.environ.get("NOTIFICATIONS_BROKER_URL", DEFAULT_BROKER_URL).rstrip("/") + "/api/v1/agent-lifecycle"
    request = urllib.request.Request(
        url,
        data=payload,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=DEFAULT_TIMEOUT_SECONDS) as response:
            return response.status == 202
    except (OSError, urllib.error.URLError, TimeoutError):
        return False


def process_notification_stdin(
    provider: str,
    *,
    raw_stdin: str,
    home_dir: Path | str | None = None,
    event_name_hint: str | None = None,
    publisher: Callable[[AgentLifecycleNotice], bool] = publish_lifecycle_notice,
) -> AgentLifecycleNotice | None:
    """Parse and publish one bounded hook event; all errors are intentionally fail-open."""
    try:
        if len(raw_stdin.encode("utf-8", errors="replace")) > MAX_HOOK_STDIN_BYTES:
            return None
        payload = json.loads(raw_stdin)
        if not isinstance(payload, dict):
            return None
        if event_name_hint and not (payload.get("hook_event_name") or payload.get("hookEventName")):
            key = "hookEventName" if provider == "agy" else "hook_event_name"
            payload[key] = event_name_hint
        resolved_home = resolve_home_dir(home_dir)
        environment = load_or_create_environment(resolved_home, persist=False)
        notice = build_lifecycle_notice(provider, payload, environment.environment_id, home_dir=resolved_home)
        if notice is not None:
            publisher(notice)
        return notice
    except Exception:
        return None


def run_notification_shim(
    provider: str,
    *,
    stdin_stream: TextIO | None = None,
    stdout_stream: TextIO | None = None,
    home_dir: Path | str | None = None,
    event_name_hint: str | None = None,
    publisher: Callable[[AgentLifecycleNotice], bool] = publish_lifecycle_notice,
) -> int:
    """Provider-safe CLI hook entry point; emits only an empty JSON response and exits zero."""
    in_stream = stdin_stream if stdin_stream is not None else sys.stdin
    out_stream = stdout_stream if stdout_stream is not None else sys.stdout
    try:
        raw_text = in_stream.read(MAX_HOOK_STDIN_BYTES + 1)
    except Exception:
        raw_text = ""
    process_notification_stdin(
        provider,
        raw_stdin=raw_text,
        home_dir=home_dir,
        event_name_hint=event_name_hint,
        publisher=publisher,
    )
    try:
        out_stream.write("{}\n")
        out_stream.flush()
    except Exception:
        pass
    return 0
