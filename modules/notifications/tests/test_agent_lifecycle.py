from __future__ import annotations

import hashlib

import pytest
from fastapi.testclient import TestClient

from notifications.agent_lifecycle import AgentLifecycleEvent, render_agent_lifecycle
from notifications.ingest import create_ingest_app
from notifications.models import DeliveryReceipt
from notifications.storage import StorageEngine


def _event(status: str = "awaiting_input") -> AgentLifecycleEvent:
    return AgentLifecycleEvent(
        slot_id="slot-42",
        gui_alias="Intelligent-Verification",
        agent_number=2,
        agent_name="verification-impact-analysis",
        provider="agy",
        status=status,
        occurred_at="2026-12-01T12:34:56Z",
    )


def test_agent_notification_has_stable_per_slot_identity_and_required_context():
    first = render_agent_lifecycle(_event())
    second = render_agent_lifecycle(_event().model_copy(update={"occurred_at": "2026-12-01T12:35:00Z"}))

    expected_tag = hashlib.sha256(b"slot-42").hexdigest()[:32]
    assert first.tag == second.tag == expected_tag
    assert first.group == second.group == "llmd"
    assert first.title == "LLMD — Intelligent-Verification"
    assert "Agent #2 — verification-impact-analysis" in first.body
    assert "AGY · Awaiting input" in first.body
    assert "2026-12-01T12:34:56Z" in first.body
    other_slot = render_agent_lifecycle(_event().model_copy(update={"slot_id": "slot-43"}))
    assert other_slot.tag != first.tag


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("awaiting_input", "open"),
        ("approval_required", "open"),
        ("execution_failure", "open"),
        ("session_exit", "open"),
        ("resumed", "clear"),
    ],
)
def test_agent_status_maps_to_show_or_targeted_clear(status: str, expected: str):
    notification = render_agent_lifecycle(_event(status))
    assert notification.lifecycle == expected


def test_repeated_lifecycle_updates_replace_one_slot_entry_and_resume_targets_clear():
    first = render_agent_lifecycle(_event("response_finished"))
    repeated = render_agent_lifecycle(_event("response_finished").model_copy(update={
        "occurred_at": "2026-12-01T12:35:00Z"
    }))
    resumed = render_agent_lifecycle(_event("resumed"))

    assert first.tag == repeated.tag == resumed.tag
    assert first.group == repeated.group == resumed.group == "llmd"
    assert resumed.lifecycle == "clear"


def test_agent_event_rejects_unknown_provider_and_status():
    with pytest.raises(ValueError):
        _event().model_copy(update={"provider": "other"}, deep=True).model_validate(
            _event().model_dump() | {"provider": "other"}
        )
    with pytest.raises(ValueError):
        AgentLifecycleEvent.model_validate(_event().model_dump() | {"status": "finished_maybe"})


def test_authenticated_agent_lifecycle_route_uses_guarded_sink_and_rejects_extra_payload(tmp_path):
    class GuardedSink:
        provider_id = "guarded"

        def __init__(self):
            self.items = []

        async def send(self, item):
            self.items.append(item)
            return DeliveryReceipt(provider_id=self.provider_id, status="provider_accepted")

    sink = GuardedSink()
    storage = StorageEngine(tmp_path / "events.db")
    storage.migrate()
    storage.close()
    app = create_ingest_app(storage, auth_token="local-test-token", agent_lifecycle_delivery=sink)
    with TestClient(app) as client:
        payload = _event().model_dump()
        payload["transcript"] = "must never be accepted"

        rejected = client.post(
            "/api/v1/agent-lifecycle", json=payload, headers={"Authorization": "Bearer local-test-token"}
        )
        assert rejected.status_code == 400
        assert sink.items == []

        payload.pop("transcript")
        response = client.post(
            "/api/v1/agent-lifecycle", json=payload, headers={"Authorization": "Bearer local-test-token"}
        )
        assert response.status_code == 202
        assert sink.items[0].tag == hashlib.sha256(b"slot-42").hexdigest()[:32]
        assert sink.items[0].body.startswith("Agent #2")
