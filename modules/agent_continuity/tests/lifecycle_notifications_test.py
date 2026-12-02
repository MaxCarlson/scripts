from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agent_continuity.lifecycle_notifications import (
    build_lifecycle_notice,
    classify_hook_status,
    resolve_slot_for_native_session,
)


@pytest.mark.parametrize(
    ("provider", "payload", "expected"),
    [
        ("codex", {"hook_event_name": "PermissionRequest"}, "approval_required"),
        ("codex", {"hook_event_name": "SessionEnd"}, "session_exit"),
        ("codex", {"hook_event_name": "UserPromptSubmit"}, "resumed"),
        ("agy", {"hookEventName": "Stop", "fullyIdle": True, "terminationReason": "error"}, "execution_failure"),
        ("agy", {"hookEventName": "Stop", "fullyIdle": True}, "response_finished"),
        ("agy", {"hookEventName": "Stop", "fullyIdle": True, "terminationReason": "MAX_INVOCATIONS"}, "response_finished"),
        ("agy", {"hookEventName": "Stop", "fullyIdle": True, "terminationReason": "MAX_TOKEN_BUDGET_EXCEEDED"}, "response_finished"),
        ("agy", {"hookEventName": "PostToolUse", "error": "exit status 1"}, "execution_failure"),
        ("codex", {"hook_event_name": "Stop", "stop_hook_active": False}, "response_finished"),
        ("claude", {"hook_event_name": "Notification", "notification_type": "permission_prompt"}, "approval_required"),
        ("claude", {"hook_event_name": "Notification", "notification_type": "agent_needs_input"}, "awaiting_input"),
        ("claude", {"hook_event_name": "Stop", "background_tasks": [], "session_crons": []}, "response_finished"),
        ("claude", {"hook_event_name": "StopFailure"}, "execution_failure"),
        ("claude", {"hook_event_name": "SessionEnd", "reason": "logout"}, "session_exit"),
        ("claude", {"hook_event_name": "SessionEnd", "reason": "clear"}, "resumed"),
        ("claude", {"hook_event_name": "SessionEnd", "reason": "resume"}, "resumed"),
    ],
)
def test_classifies_native_lifecycle_events(provider: str, payload: dict, expected: str):
    assert classify_hook_status(provider, payload) == expected


def test_claude_unknown_session_end_reason_is_not_falsely_reported_as_exit():
    assert classify_hook_status("claude", {"hook_event_name": "SessionEnd"}) is None
    assert classify_hook_status("claude", {"hook_event_name": "SessionEnd", "reason": "unknown"}) is None


@pytest.mark.parametrize(
    ("provider", "payload"),
    [
        ("codex", {"hook_event_name": "Stop", "stop_hook_active": True}),
        ("agy", {"hookEventName": "Stop", "fullyIdle": False}),
        ("agy", {"hookEventName": "Stop", "fullyIdle": True, "continuationActive": True}),
        ("agy", {"hookEventName": "Stop", "fullyIdle": True, "terminationReason": "USER_CANCELED"}),
        ("claude", {"hook_event_name": "Stop", "background_tasks": [{"type": "shell"}]}),
        ("claude", {"hook_event_name": "Stop", "session_crons": [{"id": "scheduled"}]}),
    ],
)
def test_suppresses_premature_completion_during_continuation_or_background_work(provider: str, payload: dict):
    assert classify_hook_status(provider, payload) is None


def test_model_request_success_is_not_treated_as_resume_or_idle():
    assert classify_hook_status("codex", {"hook_event_name": "PostModelRequest", "status": "completed"}) is None


def test_codex_failed_model_attempt_is_not_reported_as_terminal_execution_failure():
    assert classify_hook_status("codex", {"hook_event_name": "PostModelRequest", "status": "failed"}) is None


def _registry_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE dispatcher_gui_conversations (gui_id TEXT PRIMARY KEY, alias TEXT NOT NULL);
        CREATE TABLE agent_slots (
            slot_id TEXT PRIMARY KEY, gui_id TEXT NOT NULL, name TEXT NOT NULL,
            state TEXT NOT NULL, agent_number INTEGER
        );
        CREATE TABLE agent_slot_activations (
            activation_id TEXT PRIMARY KEY, slot_id TEXT NOT NULL, sequence INTEGER NOT NULL,
            provider TEXT NOT NULL, environment_id TEXT NOT NULL, native_session_id TEXT NOT NULL
        );
        INSERT INTO dispatcher_gui_conversations VALUES ('gui-1', 'Intelligent-Verification');
        INSERT INTO agent_slots VALUES ('slot-1', 'gui-1', 'verification-impact-analysis', 'active', 2);
        INSERT INTO agent_slot_activations VALUES ('act-1', 'slot-1', 1, 'codex', 'env-win', 'session-1');
        """
    )
    conn.commit()
    conn.close()


def test_slot_resolution_requires_exact_provider_environment_and_current_native_session(tmp_path: Path):
    _registry_db(tmp_path / "index.sqlite")
    slot = resolve_slot_for_native_session("codex", "env-win", "session-1", home_dir=tmp_path)

    assert slot is not None
    assert slot["gui_alias"] == "Intelligent-Verification"
    assert slot["agent_number"] == 2
    assert resolve_slot_for_native_session("codex", "env-wsl", "session-1", home_dir=tmp_path) is None
    assert resolve_slot_for_native_session("claude", "env-win", "session-1", home_dir=tmp_path) is None
    assert resolve_slot_for_native_session("codex", "env-win", "old-session", home_dir=tmp_path) is None


def test_notice_contains_no_provider_prompt_or_transcript_fields(tmp_path: Path):
    _registry_db(tmp_path / "index.sqlite")

    def fixed_time() -> datetime:
        return datetime(2026, 12, 1, 12, 34, 56, tzinfo=UTC)

    notice = build_lifecycle_notice(
        "codex",
        {
            "hook_event_name": "Stop",
            "session_id": "session-1",
            "prompt": "private prompt",
            "last_assistant_message": "private answer",
            "transcript_path": "C:/private/transcript.jsonl",
        },
        "env-win",
        home_dir=tmp_path,
        now=fixed_time,
    )

    assert notice is not None
    assert notice.to_dict() == {
        "slot_id": "slot-1",
        "gui_alias": "Intelligent-Verification",
        "agent_number": 2,
        "agent_name": "verification-impact-analysis",
        "provider": "codex",
        "status": "response_finished",
        "occurred_at": "2026-12-01T12:34:56Z",
        "environment_id": "env-win",
        "native_session_id": "session-1",
        "activation_id": "act-1",
        "activation_sequence": 1,
    }
