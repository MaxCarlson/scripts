from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from notifications.broker_host import create_managed_app
from notifications.models import DeliveryReceipt, RenderedNotification
from notifications.outbox import OutboxWorker
from notifications.storage import StorageEngine

AGENT_CONTINUITY_ROOT = Path(__file__).resolve().parents[2] / "agent_continuity"
if str(AGENT_CONTINUITY_ROOT) not in sys.path:
    sys.path.insert(0, str(AGENT_CONTINUITY_ROOT))

from agent_continuity.lifecycle_notifications import (  # noqa: E402
    AgentLifecycleNotice,
    build_lifecycle_notice,
    publish_lifecycle_notice,
    process_notification_stdin,
)


TOKEN = "T" * 40
ENVIRONMENT_ID = "offline-env"
NATIVE_SESSION_ID = "offline-codex-session"
SLOT_ID = "offline-slot-2"
ACTIVATION_ID = "activation-current"


def _registry(path: Path) -> None:
    connection = sqlite3.connect(path)
    connection.executescript(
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
        INSERT INTO dispatcher_gui_conversations VALUES ('offline-gui', 'Verification');
        INSERT INTO agent_slots VALUES ('offline-slot-2', 'offline-gui', 'verification-worker', 'active', 2);
        INSERT INTO agent_slot_activations VALUES
            ('activation-current', 'offline-slot-2', 2, 'codex', 'offline-env', 'offline-codex-session');
        """
    )
    connection.commit()
    connection.close()


class _ResponseContext:
    def __init__(self, status_code: int):
        self.status = status_code

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _GuardedSink:
    provider_id = "windows"

    def __init__(self):
        self.items: list[RenderedNotification] = []
        self.retry_first = True

    async def send(self, item: RenderedNotification) -> DeliveryReceipt:
        self.items.append(item)
        if self.retry_first:
            self.retry_first = False
            return DeliveryReceipt(
                provider_id=self.provider_id,
                status="retryable_error",
                error_category="guarded_sink_offline",
                error_message="disposable helper unavailable",
            )
        return DeliveryReceipt(provider_id=self.provider_id, status="provider_accepted")


def test_broker_restart_preserves_outbox_retry_and_clears_only_current_slot(tmp_path, monkeypatch):
    registry_home = tmp_path / "llmd-home"
    registry_home.mkdir()
    (registry_home / "environment.json").write_text(
        json.dumps(
            {
                "environment_id": ENVIRONMENT_ID,
                "runtime_kind": "windows",
                "hostname": "offline-test-host",
                "label": "Offline test host",
                "created_at": "2026-12-01T00:00:00Z",
                "last_seen_at": "2026-12-01T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    _registry(registry_home / "index.sqlite")

    storage = StorageEngine(tmp_path / "events.db")
    storage.migrate()
    app = create_managed_app(
        storage,
        auth_token=TOKEN,
        instance_id="offline-instance",
        host="127.0.0.1",
        port=1236,
        request_shutdown=lambda _instance_id: None,
        agent_lifecycle_validator=lambda event: (
            event.slot_id == SLOT_ID
            and event.environment_id == ENVIRONMENT_ID
            and event.native_session_id == NATIVE_SESSION_ID
            and event.activation_id == ACTIVATION_ID
            and event.activation_sequence == 2
        ),
    )
    token_path = tmp_path / "secrets" / "token"
    token_path.parent.mkdir()
    token_path.write_text(TOKEN, encoding="ascii")
    monkeypatch.setenv("NOTIFICATIONS_TOKEN_FILE", str(token_path))
    monkeypatch.delenv("NOTIFICATIONS_TOKEN", raising=False)
    monkeypatch.delenv("NOTIFICATIONS_INGEST_TOKEN", raising=False)
    monkeypatch.setenv("NOTIFICATIONS_BROKER_URL", "http://127.0.0.1:1236")

    with TestClient(app) as client:
        def local_transport(request, timeout):
            assert timeout <= 2.0
            response = client.post(
                "/api/v1/agent-lifecycle",
                content=request.data,
                headers={key: value for key, value in request.header_items()},
            )
            return _ResponseContext(response.status_code)

        monkeypatch.setattr("agent_continuity.lifecycle_notifications.urllib.request.urlopen", local_transport)

        headers = {"Authorization": f"Bearer {TOKEN}"}
        hook_notice = process_notification_stdin(
            "codex",
            raw_stdin=json.dumps(
                {
                    "hook_event_name": "Stop",
                    "session_id": NATIVE_SESSION_ID,
                    "prompt": "private prompt must not be delivered",
                    "last_assistant_message": "private answer must not be delivered",
                    "transcript_path": "C:/private/transcript.jsonl",
                }
            ),
            home_dir=registry_home,
            publisher=publish_lifecycle_notice,
        )
        assert hook_notice is not None and hook_notice.status == "response_finished"

        unauthorized = client.post(
            "/api/v1/agent-lifecycle",
            content=json.dumps(hook_notice.to_dict()),
            headers={"Authorization": "Bearer wrong-token"},
        )
        assert unauthorized.status_code == 401

        stale = hook_notice.to_dict() | {
            "activation_id": "activation-old",
            "activation_sequence": 1,
        }
        rejected = client.post("/api/v1/agent-lifecycle", json=stale, headers=headers)
        assert rejected.status_code == 409

        first = hook_notice
        first_outcomes: list[bool] = []
        with ThreadPoolExecutor(max_workers=4) as pool:
            first_outcomes.extend(pool.map(lambda _index: publish_lifecycle_notice(first), range(4)))
        assert first_outcomes == [True] * 4

        first_time = datetime.fromisoformat(first.occurred_at.replace("Z", "+00:00"))
        resumed = build_lifecycle_notice(
            "codex",
            {"hook_event_name": "UserPromptSubmit", "session_id": NATIVE_SESSION_ID},
            ENVIRONMENT_ID,
            home_dir=registry_home,
            now=lambda: first_time + timedelta(seconds=1),
        )
        assert resumed is not None and resumed.status == "resumed"
        assert publish_lifecycle_notice(resumed) is True

        with storage.connect() as connection:
            assert connection.execute("SELECT COUNT(*) FROM events WHERE source='llmd'").fetchone()[0] == 2
            assert connection.execute("SELECT COUNT(*) FROM outbox WHERE provider_id='windows'").fetchone()[0] == 2

    # The broker can stop after the transaction commits; the outbox remains durable.
    storage.close()
    recovered_storage = StorageEngine(tmp_path / "events.db")
    sink = _GuardedSink()
    worker = OutboxWorker(recovered_storage, {"windows": sink})
    assert asyncio.run(worker.process_pending_once()) == 2
    assert len(sink.items) == 1
    with recovered_storage.connect() as connection:
        connection.execute(
            "UPDATE outbox SET next_retry_at='2000-01-01T00:00:00Z' WHERE status='retryable_error'"
        )
    assert asyncio.run(worker.process_pending_once()) == 1

    delivered = sink.items[-1]
    expected_tag = hashlib.sha256(SLOT_ID.encode("utf-8")).hexdigest()[:32]
    assert delivered.tag == expected_tag
    assert delivered.group == "llmd"
    assert delivered.lifecycle == "clear"
    assert delivered.app_id == "MaxCarlson.LLMD.AgentNotifications"
    assert "Verification" in delivered.title
    assert "Agent #2 — verification-worker" in delivered.body
    assert "Codex · Work resumed" in delivered.body
    assert NATIVE_SESSION_ID not in delivered.body
    recovered_storage.close()


def test_hook_transport_failure_is_fail_open_and_does_not_leak_payload(tmp_path, monkeypatch):
    token_path = tmp_path / "token"
    token_path.write_text(TOKEN, encoding="ascii")
    monkeypatch.setenv("NOTIFICATIONS_TOKEN_FILE", str(token_path))
    monkeypatch.delenv("NOTIFICATIONS_TOKEN", raising=False)
    monkeypatch.setattr(
        "agent_continuity.lifecycle_notifications.urllib.request.urlopen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("offline")),
    )
    event = AgentLifecycleNotice(
        slot_id=SLOT_ID,
        gui_alias="Verification",
        agent_number=2,
        agent_name="verification-worker",
        provider="codex",
        status="response_finished",
        occurred_at="2026-12-01T20:00:00Z",
        environment_id=ENVIRONMENT_ID,
        native_session_id=NATIVE_SESSION_ID,
        activation_id=ACTIVATION_ID,
        activation_sequence=2,
    )

    assert publish_lifecycle_notice(event) is False
