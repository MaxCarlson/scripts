"""Offline qualification tests for Claude supervisor, Channels, and goal boundaries."""

from __future__ import annotations

from datetime import UTC, datetime
import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_continuity.dispatcher import DispatcherService
from agent_continuity.messaging import (
    MessageStore,
    RecipientSelection,
    TransportOutcome,
    resolve_message_recipients,
)
from agent_continuity.messaging_transports import deliver_one
from agent_continuity.providers.claude_readiness import (
    ClaudeChannelTransport,
    ClaudeGoalAdapter,
    ClaudeSupervisorInspector,
)
from agent_continuity.runtime_discovery import (
    EvidenceAvailability,
    MatchStatus,
    ProcessIdentity,
    ProcessLiveness,
)


def _bind_claude_runtime(d: DispatcherService, pairs: tuple[tuple[str, str], ...]) -> None:
    observations = {}
    for idx, (slot_name, sid) in enumerate(pairs, start=1):
        slot = d.get_slot(gui="GUI", name=slot_name)
        act = slot["current"]
        d.record_terminal_launch({
            "launch_id": f"launch-{slot_name}",
            "terminal_session_id": str(uuid.uuid4()),
            "slot_id": slot["slot_id"],
            "slot_name": slot_name,
            "gui_id": slot["gui_id"],
            "gui_alias": "GUI",
            "provider": "claude",
            "native_session_id": sid,
            "environment_id": act["environment_id"],
            "launch_started_at": "2026-12-06T00:00:00+00:00",
            "status": "running",
        })
        observations[("claude", act["environment_id"], sid)] = SimpleNamespace(
            captured_at=datetime.now(UTC),
            process_session_match=MatchStatus.EXACT,
            process_liveness=ProcessLiveness.RUNNING,
            process_availability=EvidenceAvailability.COMPLETE,
            identity_conflict=False,
            evidence_conflict=False,
            management=None,
            processes=(SimpleNamespace(identity=ProcessIdentity(1000 + idx, 323_000 + idx, 0)),),
        )
    d.observe_runtime_sessions = lambda requests: {k: observations[k] for k in requests if k in observations}
    d.observe_runtime_session = lambda provider, env_id, sid: observations.get((provider, env_id, sid))


def test_claude_supervisor_inspector_separates_ids_and_rejects_malformed() -> None:
    inspector = ClaudeSupervisorInspector()
    assert inspector.supports_noninteractive_inject is False
    raw = json.dumps([
        {"id": "bg-1", "sessionId": "11111111-1111-4111-8111-111111111111", "name": "worker-1", "cwd": "C:/repo/a", "status": "running"},
        {"id": "bg-2", "sessionId": "22222222-2222-4222-8222-222222222222", "name": "worker-2", "cwd": "C:/repo/b", "status": "stopped"},
    ])
    filtered = inspector.parse_agents_json(raw, expected_cwd="C:/repo/a")
    assert len(filtered) == 1
    assert filtered[0].supervisor_id == "bg-1"
    assert filtered[0].native_session_id == "11111111-1111-4111-8111-111111111111"

    with pytest.raises(ValueError):
        inspector.parse_agents_json("{bad-json")
    with pytest.raises(ValueError):
        inspector.parse_agents_json(json.dumps([{"id": "bg-1"}, {"id": "bg-1"}]))
    with pytest.raises(ValueError):
        inspector.parse_agents_json(json.dumps([
            {"id": "bg-1", "sessionId": "same-sid"},
            {"id": "bg-2", "sessionId": "same-sid"},
        ]))


def test_claude_channel_transport_remains_unsupported_and_queue_only(tmp_path: Path) -> None:
    home = tmp_path / "home"
    d = DispatcherService(home_dir=home)
    d.create_gui(alias="GUI", apply=True)
    sid = str(uuid.uuid4())
    d.create_slot(gui="GUI", name="ClaudeWorker", apply=True)
    d.attach_session(gui="GUI", name="ClaudeWorker", provider="claude", session_id=sid, apply=True)
    _bind_claude_runtime(d, (("ClaudeWorker", sid),))

    store = MessageStore(home_dir=home)
    recipients = resolve_message_recipients(
        d, RecipientSelection(gui="GUI", agent="ClaudeWorker")
    ).recipients
    msg = store.enqueue("Inspect status", recipients)
    recipient = msg.recipients[0]

    transport = ClaudeChannelTransport()
    cap = transport.capability(recipient.snapshot)
    assert cap.supported is False
    assert cap.code == "claude_channels_unsupported"
    assert deliver_one(store, d, msg.message_id, recipient.recipient_id, transport) is None

    receipt = transport.deliver(recipient.snapshot, "Inspect status", start_idle_turn=True)
    assert receipt.outcome is TransportOutcome.FAILED
    assert receipt.detail == "claude_channels_unsupported"


def test_claude_goal_adapter_preserves_explicit_unsupported_and_fallback() -> None:
    adapter = ClaudeGoalAdapter()
    status = adapter.read_goal_status(native_session_id="sid-1", slot_workflow_type="goal")
    assert status.native_goal_state == "unsupported"
    assert status.goal_api_supported is False
    assert status.slot_workflow_type == "goal"

    fallback = adapter.plain_objective_fallback(native_session_id="sid-1", objective="Check logs")
    assert fallback["mode"] == "plain_objective_fallback"
    assert fallback["native_goal_activated"] is False
    assert fallback["starts_new_turn"] is False
    assert fallback["operator_mediated"] is True
    assert fallback["widens_permissions"] is False
