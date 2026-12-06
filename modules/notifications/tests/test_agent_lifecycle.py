from __future__ import annotations

import hashlib

import pytest
from fastapi.testclient import TestClient

from notifications.agent_lifecycle import AgentLifecycleEvent, render_agent_lifecycle
from notifications.ingest import create_ingest_app
from notifications.models import DeliveryReceipt
from notifications.models import RenderedNotification
from notifications.outbox import OutboxWorker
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


@pytest.mark.asyncio
async def test_lifecycle_route_persists_replaces_and_clears_only_the_latest_slot_state(tmp_path):
    class GuardedSink:
        provider_id = "windows"

        def __init__(self):
            self.items: list[RenderedNotification] = []

        async def send(self, item):
            self.items.append(item)
            return DeliveryReceipt(provider_id=self.provider_id, status="provider_accepted")

    storage = StorageEngine(tmp_path / "events.db")
    storage.migrate()
    sink = GuardedSink()
    app = create_ingest_app(
        storage,
        auth_token="local-test-token",
        agent_lifecycle_validator=lambda event: True,
    )
    headers = {"Authorization": "Bearer local-test-token"}
    provenance = {
        "environment_id": "env-1",
        "native_session_id": "native-1",
        "activation_id": "activation-1",
        "activation_sequence": 1,
    }
    with TestClient(app) as client:
        first = _event("awaiting_input").model_dump() | provenance
        resumed = _event("resumed").model_dump() | provenance | {"occurred_at": "2026-12-01T12:34:57Z"}
        assert client.post("/api/v1/agent-lifecycle", json=first, headers=headers).json()["queued"] is True
        assert client.post("/api/v1/agent-lifecycle", json=resumed, headers=headers).json()["queued"] is True

    processed = await OutboxWorker(storage, {"windows": sink}).process_pending_once()
    assert processed == 2
    assert len(sink.items) == 1
    assert sink.items[0].lifecycle == "clear"
    assert sink.items[0].app_id == "MaxCarlson.LLMD.AgentNotifications"
    assert sink.items[0].body.startswith("Agent #2")
    assert "native-1" not in sink.items[0].body


@pytest.mark.asyncio
async def test_outbox_lifecycle_delivery_honors_banner_and_sound_settings(tmp_path, monkeypatch):
    class GuardedSink:
        provider_id = "windows"

        def __init__(self):
            self.items: list[RenderedNotification] = []

        async def send(self, item):
            self.items.append(item)
            return DeliveryReceipt(provider_id=self.provider_id, status="provider_accepted")

    monkeypatch.setenv("LLMD_NOTIFICATION_SUPPRESS_BANNER", "true")
    monkeypatch.setenv("LLMD_NOTIFICATION_SOUND", "false")
    storage = StorageEngine(tmp_path / "events.db")
    storage.migrate()
    sink = GuardedSink()
    app = create_ingest_app(
        storage,
        auth_token="local-test-token",
        agent_lifecycle_validator=lambda event: True,
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/agent-lifecycle",
            json=_event("awaiting_input").model_dump() | {
                "environment_id": "env-1",
                "native_session_id": "native-1",
                "activation_id": "activation-1",
                "activation_sequence": 1,
            },
            headers={"Authorization": "Bearer local-test-token"},
        )
        assert response.status_code == 202
        assert response.json()["queued"] is True

    assert await OutboxWorker(storage, {"windows": sink}).process_pending_once() == 1
    assert len(sink.items) == 1
    assert sink.items[0].suppress_popup is True
    assert sink.items[0].sound_enabled is False


@pytest.mark.asyncio
async def test_newer_activation_wins_outbox_supersession_when_wall_clock_goes_backwards(tmp_path):
    class GuardedSink:
        provider_id = "windows"

        def __init__(self):
            self.items: list[RenderedNotification] = []

        async def send(self, item):
            self.items.append(item)
            return DeliveryReceipt(provider_id=self.provider_id, status="provider_accepted")

    storage = StorageEngine(tmp_path / "events.db")
    storage.migrate()
    sink = GuardedSink()
    app = create_ingest_app(
        storage,
        auth_token="local-test-token",
        agent_lifecycle_validator=lambda event: True,
    )
    headers = {"Authorization": "Bearer local-test-token"}
    first_activation = {
        "environment_id": "env-1",
        "native_session_id": "native-agy",
        "activation_id": "activation-1",
        "activation_sequence": 1,
    }
    next_activation = {
        "environment_id": "env-1",
        "native_session_id": "native-codex",
        "activation_id": "activation-2",
        "activation_sequence": 2,
    }
    with TestClient(app) as client:
        old_status = _event("awaiting_input").model_dump() | first_activation
        new_status = (
            _event("execution_failure")
            .model_copy(update={"provider": "codex"})
            .model_dump()
            | next_activation
            | {"occurred_at": "2026-12-01T12:30:00Z"}
        )
        assert client.post("/api/v1/agent-lifecycle", json=old_status, headers=headers).json()["queued"]
        assert client.post("/api/v1/agent-lifecycle", json=new_status, headers=headers).json()["queued"]

    await OutboxWorker(storage, {"windows": sink}).process_pending_once()
    assert len(sink.items) == 1
    assert "Codex · Execution failed" in sink.items[0].body


def test_lifecycle_route_rejects_switched_and_out_of_order_activations(tmp_path):
    storage = StorageEngine(tmp_path / "events.db")
    storage.migrate()
    app = create_ingest_app(
        storage,
        auth_token="local-test-token",
        agent_lifecycle_validator=lambda event: event.activation_id == "activation-2",
    )
    headers = {"Authorization": "Bearer local-test-token"}
    with TestClient(app) as client:
        old_provider = _event().model_dump() | {
            "environment_id": "env-1",
            "native_session_id": "native-old",
            "activation_id": "activation-1",
            "activation_sequence": 1,
        }
        assert client.post("/api/v1/agent-lifecycle", json=old_provider, headers=headers).status_code == 409

        current = old_provider | {
            "native_session_id": "native-new",
            "activation_id": "activation-2",
            "activation_sequence": 2,
            "occurred_at": "2026-12-01T12:35:00Z",
        }
        assert client.post("/api/v1/agent-lifecycle", json=current, headers=headers).json()["queued"] is True

        delayed = current | {"occurred_at": "2026-12-01T12:34:59Z", "status": "resumed"}
        assert client.post("/api/v1/agent-lifecycle", json=delayed, headers=headers).json()["status"] == "superseded"
