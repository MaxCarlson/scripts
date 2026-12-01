from __future__ import annotations

import os
import subprocess
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from notifications.ingest import create_ingest_app
from notifications.storage import StorageEngine


def test_agent_lifecycle_rejects_oversized_body_before_json_decode(tmp_path):
    storage = StorageEngine(tmp_path / "events.db")
    storage.migrate()
    app = create_ingest_app(storage, auth_token="local-test-token")

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/agent-lifecycle",
            content=b"{" + b" " * 20_000 + b"}",
            headers={"Authorization": "Bearer local-test-token", "Content-Type": "application/json"},
        )

    assert response.status_code == 413


def test_managed_status_and_shutdown_require_exact_authenticated_instance(tmp_path):
    from notifications.broker_host import create_managed_app

    storage = StorageEngine(tmp_path / "events.db")
    storage.migrate()
    requested_shutdown: list[str] = []
    app = create_managed_app(
        storage,
        auth_token="local-test-token",
        instance_id="instance-123",
        host="127.0.0.1",
        port=1236,
        request_shutdown=requested_shutdown.append,
    )

    with TestClient(app) as client:
        assert client.get("/api/v1/managed/status").status_code == 401
        headers = {"Authorization": "Bearer local-test-token"}
        status = client.get("/api/v1/managed/status", headers=headers)
        assert status.status_code == 200
        assert status.json() == {
            "service": "scripts-notifications-broker",
            "instance_id": "instance-123",
            "pid": os.getpid(),
            "host": "127.0.0.1",
            "port": 1236,
        }
        wrong_instance = client.post(
            "/api/v1/managed/shutdown", json={"instance_id": "other"}, headers=headers
        )
        assert wrong_instance.status_code == 409
        assert requested_shutdown == []

        accepted = client.post(
            "/api/v1/managed/shutdown", json={"instance_id": "instance-123"}, headers=headers
        )
        assert accepted.status_code == 202
        assert requested_shutdown == ["instance-123"]


def test_managed_host_rejects_non_loopback_binding(tmp_path):
    from notifications.broker_host import BrokerHostConfig

    with pytest.raises(ValueError, match="127.0.0.1"):
        BrokerHostConfig(db_path=tmp_path / "events.db", host="0.0.0.0")


def test_request_limit_exit_is_distinguished_from_graceful_shutdown():
    from notifications.broker_host import BROKER_RESTART_EXIT_CODE, _worker_exit_code

    exhausted = SimpleNamespace(
        started=True,
        should_exit=False,
        server_state=SimpleNamespace(total_requests=20_000),
    )
    graceful = SimpleNamespace(
        started=True,
        should_exit=True,
        server_state=SimpleNamespace(total_requests=20_000),
    )
    failed_start = SimpleNamespace(
        started=False,
        should_exit=False,
        server_state=SimpleNamespace(total_requests=0),
    )

    assert _worker_exit_code(exhausted) == BROKER_RESTART_EXIT_CODE
    assert _worker_exit_code(exhausted, managed_shutdown=True) == 0
    assert _worker_exit_code(graceful) == 0
    assert _worker_exit_code(failed_start) == 1


def test_supervisor_restarts_worker_with_a_new_identity_after_request_cap():
    from notifications.broker_host import BROKER_RESTART_EXIT_CODE, _supervise_workers

    identities: list[str] = []
    outcomes = iter((BROKER_RESTART_EXIT_CODE, 0))

    def run_worker(instance_id: str) -> int:
        identities.append(instance_id)
        return next(outcomes)

    result = _supervise_workers(run_worker)

    assert result == 0
    assert len(identities) == 2
    assert identities[0] != identities[1]


def test_windows_pid_probe_recognizes_current_process_and_rejects_invalid_pid():
    if os.name != "nt":
        pytest.skip("Windows process-handle behavior")

    from notifications.broker_host import _pid_is_running

    assert _pid_is_running(os.getpid()) is True
    assert _pid_is_running(0xFFFFFFFF) is False


def test_supervisor_launches_a_fresh_worker_process_and_clears_only_its_record(tmp_path, monkeypatch):
    from notifications.broker_host import (
        BROKER_RESTART_EXIT_CODE,
        SERVICE_ID,
        _run_worker_process,
        _write_instance_record,
    )
    from notifications.broker_host import BrokerHostConfig

    config = BrokerHostConfig(
        db_path=tmp_path / "events.db",
        token_file=tmp_path / "token",
        state_dir=tmp_path / "state",
    )
    config.effective_state_dir.mkdir(parents=True)
    instance_id = "recycled-worker-instance"
    worker_pid = 4321
    _write_instance_record(
        config.instance_path,
        {
            "service": SERVICE_ID,
            "instance_id": instance_id,
            "pid": worker_pid,
            "host": "127.0.0.1",
            "port": config.port,
        },
    )
    launches = []

    class ExitedWorker:
        pid = worker_pid

        def wait(self):
            return BROKER_RESTART_EXIT_CODE

    def fake_popen(argv, **kwargs):
        launches.append((argv, kwargs))
        return ExitedWorker()

    monkeypatch.setattr("notifications.broker_host.subprocess.Popen", fake_popen)
    monkeypatch.setattr("notifications.broker_host._log_supervisor_event", lambda *_args: None)

    result = _run_worker_process(config, instance_id)

    assert result == BROKER_RESTART_EXIT_CODE
    argv, kwargs = launches[0]
    assert "--worker-instance-id" in argv and argv[argv.index("--worker-instance-id") + 1] == instance_id
    assert "--supervisor-pid" in argv and argv[argv.index("--supervisor-pid") + 1] == str(os.getpid())
    assert kwargs["stdout"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.DEVNULL
    assert not config.instance_path.exists()
