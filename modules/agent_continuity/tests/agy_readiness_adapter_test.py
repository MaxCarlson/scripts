"""Offline qualification tests for AGY ACP, /goal, and PreInvocation boundaries."""

from __future__ import annotations

from datetime import UTC, datetime
from io import StringIO
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
import uuid

import pytest

from agent_continuity.agy_messaging_hook import run_stdio_hook
from agent_continuity.dispatcher import DispatcherService
from agent_continuity.messaging import (
    MessageStore,
    RecipientSelection,
    TransportOutcome,
    resolve_message_recipients,
)
from agent_continuity.runtime_discovery import (
    EvidenceAvailability,
    MatchStatus,
    ProcessIdentity,
    ProcessLiveness,
)
from agent_continuity.providers.agy_readiness import (
    AgyAcpReadinessAdapter,
    AgyGoalAdapter,
    build_agy_acp_command,
)


class _FakeAcpTransport:
    def __init__(self, responses: dict[str, dict[str, Any]]) -> None:
        self._responses = responses
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((method, params))
        return self._responses[method]


def test_agy_acp_command_preserves_sandbox_and_store_isolation() -> None:
    argv = build_agy_acp_command(
        app_data_dir="C:/tmp/agy-app",
        gemini_dir="C:/tmp/agy-gemini",
        additional_dirs=("C:/repo/a", "C:/repo/b"),
        sandbox=True,
        process_per_session=True,
    )
    assert argv[:4] == ["agy", "acp", "--stdio", "--process-per-session"]
    assert "--sandbox" in argv
    assert "--dangerously-skip-permissions" not in argv
    assert "--app-data-dir" in argv and "C:/tmp/agy-app" in argv
    assert "--gemini-dir" in argv and "C:/tmp/agy-gemini" in argv
    assert argv.count("--add-dir") == 2


def test_agy_acp_adapter_verifies_capabilities_ownership_and_fail_closed() -> None:
    transport = _FakeAcpTransport({
        "initialize": {
            "protocolVersion": 1,
            "agentInfo": {"name": "agy", "version": "1.5.25"},
            "agentCapabilities": {
                "loadSession": True,
                "sessionCapabilities": {
                    "resume": False,
                    "additionalDirectories": True,
                },
            },
        },
        "session/load": {
            "sessionId": "agy-sess-1",
            "cwd": "C:/repo/main",
            "additionalDirectories": ["C:/repo/extra"],
        },
    })
    adapter = AgyAcpReadinessAdapter(transport, expected_version_prefix="1.5.")

    loaded = adapter.open_session(
        action="load",
        cwd="C:/repo/main",
        session_id="agy-sess-1",
        additional_dirs=("C:/repo/extra",),
        app_data_dir="C:/tmp/agy-app",
        gemini_dir="C:/tmp/agy-gemini",
    )
    assert loaded.ok is True
    assert loaded.session_id == "agy-sess-1"
    assert loaded.effective_cwd == "C:/repo/main"
    assert loaded.effective_additional_dirs == ("C:/repo/extra",)
    assert loaded.capabilities is not None
    assert loaded.capabilities.idle_push_supported is False
    assert loaded.capabilities.goal_rpc_supported is False

    # Unsupported resume capability fails closed
    resumed = adapter.open_session(action="resume", cwd="C:/repo/main", session_id="agy-sess-1")
    assert resumed.ok is False
    assert resumed.reason == "acp_resume_session_unsupported"

    # Mismatched sessionId on load fails closed
    mismatch_transport = _FakeAcpTransport({
        "initialize": {
            "protocolVersion": 1,
            "agentInfo": {"version": "1.5.25"},
            "agentCapabilities": {"loadSession": True},
        },
        "session/load": {"sessionId": "other-session"},
    })
    mismatch = AgyAcpReadinessAdapter(mismatch_transport).open_session(
        action="load",
        cwd="C:/repo/main",
        session_id="agy-sess-1",
    )
    assert mismatch.ok is False
    assert mismatch.reason == "acp_session_identity_mismatch"


def test_agy_goal_adapter_keeps_slot_type_distinct_and_falls_back_safely() -> None:
    adapter = AgyGoalAdapter()
    unknown_status = adapter.read_goal_status(
        native_session_id="agy-conv-1",
        slot_workflow_type="goal",
    )
    assert unknown_status.native_goal_state == "unknown"
    assert unknown_status.goal_api_supported is False
    assert unknown_status.slot_workflow_type == "goal"

    observed = adapter.read_goal_status(
        native_session_id="agy-conv-1",
        slot_workflow_type="goal",
        observed_goal_state="completed",
        objective_digest="sha256:abc",
    )
    assert observed.native_goal_state == "completed"

    fallback = adapter.plan_goal_action(
        action="activate",
        native_session_id="agy-conv-1",
        objective="Run verification",
        interactive_surface_available=False,
    )
    assert fallback.supported is False
    assert fallback.mode == "plain_objective_fallback"
    assert fallback.starts_new_turn is False
    assert fallback.widens_permissions is False

    dup = adapter.plan_goal_action(
        action="replace",
        native_session_id="agy-conv-1",
        objective="Run verification",
        previous_objective_digest="sha256:same",
        new_objective_digest="sha256:same",
        interactive_surface_available=True,
    )
    assert dup.supported is False
    assert dup.reason == "duplicate_objective_suppressed"

    prepared = adapter.plan_goal_action(
        action="activate",
        native_session_id="agy-conv-1",
        objective="Finish tests",
        interactive_surface_available=True,
    )
    assert prepared.supported is True
    assert prepared.objective == "/goal Finish tests"
    assert prepared.starts_new_turn is False
    assert prepared.widens_permissions is False

    cancelled = adapter.plan_goal_action(
        action="cancel",
        native_session_id="agy-conv-1",
        interactive_surface_available=True,
    )
    assert cancelled.supported is True
    assert cancelled.action == "cancel"
    assert cancelled.objective is None

    with pytest.raises(ValueError):
        adapter.plan_goal_action(action="activate", native_session_id="agy-conv-1", objective="  ")


def test_agy_preinvocation_retained_with_restart_and_non_target_isolation(tmp_path: Path) -> None:
    home = tmp_path / "home"
    d = DispatcherService(home_dir=home)
    d.create_gui(alias="GUI", apply=True)
    d.create_slot(gui="GUI", name="Target", apply=True)
    d.create_slot(gui="GUI", name="Other", apply=True)
    d.set_workflow_type(gui="GUI", agent="Target", workflow_type="goal", apply=True)
    d.attach_session(gui="GUI", name="Target", provider="agy", session_id="agy-target-1", apply=True)
    d.attach_session(gui="GUI", name="Other", provider="agy", session_id="agy-other-1", apply=True)
    observations = {}
    for idx, (slot_name, sid) in enumerate((("Target", "agy-target-1"), ("Other", "agy-other-1")), start=1):
        slot = d.get_slot(gui="GUI", name=slot_name)
        act = slot["current"]
        d.record_terminal_launch({
            "launch_id": f"launch-{slot_name}",
            "terminal_session_id": str(uuid.uuid4()),
            "slot_id": slot["slot_id"],
            "slot_name": slot_name,
            "gui_id": slot["gui_id"],
            "gui_alias": "GUI",
            "provider": "agy",
            "native_session_id": sid,
            "environment_id": act["environment_id"],
            "launch_started_at": "2026-12-06T00:00:00+00:00",
            "status": "running",
        })
        observations[("agy", act["environment_id"], sid)] = SimpleNamespace(
            captured_at=datetime.now(UTC),
            process_session_match=MatchStatus.EXACT,
            process_liveness=ProcessLiveness.RUNNING,
            process_availability=EvidenceAvailability.COMPLETE,
            identity_conflict=False,
            evidence_conflict=False,
            management=None,
            processes=(SimpleNamespace(identity=ProcessIdentity(900 + idx, 223_000 + idx, 0)),),
        )
    d.observe_runtime_sessions = lambda requests: {k: observations[k] for k in requests if k in observations}
    d.observe_runtime_session = lambda provider, env_id, sid: observations.get((provider, env_id, sid))

    store = MessageStore(home_dir=home)
    target_recipients = resolve_message_recipients(
        d, RecipientSelection(gui="GUI", agent="Target")
    ).recipients
    msg = store.enqueue("Check status", target_recipients)

    def _invoke(payload_text: str, disp: DispatcherService = d) -> dict[str, Any]:
        out = StringIO()
        err = StringIO()
        rc = run_stdio_hook(
            StringIO(payload_text),
            out,
            err,
            home_dir=home,
            dispatcher_factory=lambda _home: disp,
        )
        assert rc == 0
        return json.loads(out.getvalue())

    # Non-target session gets nothing
    other_payload = _invoke(
        '{"hookEventName":"PreInvocation","invocationNum":1,"initialNumSteps":0,"conversationId":"agy-other-1"}'
    )
    assert other_payload == {}

    # Target session gets injectSteps and records durable UNCERTAIN
    target_payload = _invoke(
        '{"hookEventName":"PreInvocation","invocationNum":1,"initialNumSteps":0,"conversationId":"agy-target-1"}'
    )
    assert target_payload == {"injectSteps": [{"userMessage": "Check status"}]}

    # Restart/reopen preserves workflow_type and terminal uncertainty (no duplicate injection)
    reopened = DispatcherService(home_dir=home)
    reopened.observe_runtime_sessions = lambda requests: {k: observations[k] for k in requests if k in observations}
    reopened.observe_runtime_session = lambda provider, env_id, sid: observations.get((provider, env_id, sid))
    assert reopened.get_slot(gui="GUI", name="Target")["workflow_type"] == "goal"
    reopened_store = MessageStore(home_dir=home)
    attempts = reopened_store.list_attempts(msg.recipients[0].recipient_id)
    assert len(attempts) == 1
    assert attempts[0].outcome is TransportOutcome.UNCERTAIN
    assert _invoke(
        '{"hookEventName":"PreInvocation","invocationNum":2,"initialNumSteps":1,"conversationId":"agy-target-1"}',
        disp=reopened,
    ) == {}
