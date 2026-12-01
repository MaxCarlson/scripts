from __future__ import annotations

import ast
import socket
from pathlib import Path

from notifications.broker_host import BrokerHostConfig
from notifications.broker_service import (
    PowerShellTaskBackend,
    build_task_spec,
    get_broker_status,
    install_broker_task,
    start_broker,
    stop_broker,
    uninstall_broker_task,
)


class MemoryTaskBackend:
    def __init__(self, current=None):
        self.current = current
        self.installs = 0
        self.removals = 0

    def get(self, task_name):
        return self.current

    def register(self, task_name, spec):
        self.installs += 1
        self.current = {**spec, "task_name": task_name, "state": "Ready"}
        return True

    def remove(self, task_name, spec):
        self.removals += 1
        if not self.current or any(
            self.current.get(key) != spec.get(key)
            for key in (
                "task_name",
                "description",
                "executable",
                "arguments",
                "working_directory",
                "trigger",
                "trigger_enabled",
                "principal",
                "run_level",
                "hidden",
                "multiple_instances",
                "restart_count",
                "restart_interval_minutes",
                "execution_time_limit_minutes",
                "action_count",
                "trigger_count",
            )
        ):
            return False
        self.current = None
        return True


def _config(tmp_path, port=1236):
    return BrokerHostConfig(
        db_path=tmp_path / "events.db",
        token_file=tmp_path / "secrets" / "broker-token",
        state_dir=tmp_path / "broker-state",
        port=port,
    )


def test_task_install_preview_and_owned_rollback_are_reversible(tmp_path, monkeypatch):
    monkeypatch.delenv("NOTIFICATIONS_TOKEN", raising=False)
    monkeypatch.delenv("NOTIFICATIONS_INGEST_TOKEN", raising=False)
    config = _config(tmp_path)
    backend = MemoryTaskBackend()

    preview = install_broker_task(config, apply=False, backend=backend)
    assert preview["ok"] is True and preview["dry_run"] is True
    assert backend.installs == 0
    assert not config.effective_token_file.exists()

    applied = install_broker_task(config, apply=True, backend=backend)
    assert applied["ok"] is True and applied["installed"] is True
    assert backend.installs == 1
    assert not config.effective_token_file.exists()

    removal_preview = uninstall_broker_task(config, apply=False, backend=backend)
    assert removal_preview["ok"] is True and removal_preview["dry_run"] is True
    assert backend.removals == 0

    removed = uninstall_broker_task(config, apply=True, backend=backend)
    assert removed["ok"] is True and removed["uninstalled"] is True
    assert backend.removals == 1
    assert not config.effective_token_file.exists()


def test_uninstall_refuses_to_remove_a_task_with_an_unrelated_action(tmp_path):
    config = _config(tmp_path)
    backend = MemoryTaskBackend(
        {
            "task_name": "ScriptsNotificationsBroker",
            "description": "User task",
            "executable": "other.exe",
            "arguments": "--user-action",
            "working_directory": str(tmp_path),
        }
    )

    result = uninstall_broker_task(config, apply=True, backend=backend)

    assert result["ok"] is False
    assert result["state"] == "unowned_task_conflict"
    assert backend.removals == 0


def test_uninstall_rechecks_task_ownership_at_removal_time(tmp_path):
    config = _config(tmp_path)
    expected = build_task_spec(config)

    class MutatingBackend(MemoryTaskBackend):
        def remove(self, task_name, spec):
            self.removals += 1
            self.current["arguments"] = "--user-replaced-action"
            return super().remove(task_name, spec)

    backend = MutatingBackend({**expected, "state": "Ready"})

    result = uninstall_broker_task(config, apply=True, backend=backend)

    assert result["ok"] is False
    assert result["state"] == "removal_failed"
    assert backend.current["arguments"] == "--user-replaced-action"


def test_shutdown_race_rejects_a_replacement_broker_identity(tmp_path, monkeypatch):
    config = _config(tmp_path)
    config.effective_token_file.parent.mkdir(parents=True)
    config.effective_token_file.write_text("A" * 40, encoding="ascii")
    initial = {
        "ok": True,
        "state": "running",
        "owned": True,
        "instance_id": "verified-old-instance",
    }
    calls = []

    monkeypatch.setattr("notifications.broker_service.get_broker_status", lambda *_a, **_k: initial)

    def raced_request(host, port, token, path, *, payload=None):
        calls.append((path, payload))
        return 409, {"detail": "Broker instance identity mismatch", "instance_id": "new-instance"}

    monkeypatch.setattr("notifications.broker_service._request", raced_request)

    result = stop_broker(config, apply=True, backend=MemoryTaskBackend())

    assert result["ok"] is False
    assert result["state"] == "shutdown_rejected"
    assert calls == [
        ("/api/v1/managed/shutdown", {"instance_id": "verified-old-instance"})
    ]


def test_shutdown_waits_for_owned_process_exit_after_acceptance(tmp_path, monkeypatch):
    config = _config(tmp_path)
    config.effective_token_file.parent.mkdir(parents=True)
    config.effective_token_file.write_text("A" * 40, encoding="ascii")
    owned = {
        "ok": True,
        "state": "running",
        "owned": True,
        "instance_id": "verified-instance",
    }
    observations = iter((owned, owned, {"ok": True, "state": "stopped", "owned": False}))
    observed_states = []

    def status(*_args, **_kwargs):
        value = next(observations)
        observed_states.append(value["state"])
        return value

    monkeypatch.setattr("notifications.broker_service.get_broker_status", status)
    monkeypatch.setattr(
        "notifications.broker_service._request",
        lambda *_a, **_k: (202, {"instance_id": "verified-instance"}),
    )

    result = stop_broker(config, apply=True, backend=MemoryTaskBackend())

    assert result["ok"] is True
    assert result["stopped"] is True
    assert observed_states == ["running", "running", "stopped"]


def test_shutdown_reports_new_worker_after_accepted_request_without_stopping_it(tmp_path, monkeypatch):
    config = _config(tmp_path)
    config.effective_token_file.parent.mkdir(parents=True)
    config.effective_token_file.write_text("A" * 40, encoding="ascii")
    old = {
        "ok": True,
        "state": "running",
        "owned": True,
        "instance_id": "old-instance",
    }
    replacement = {
        "ok": True,
        "state": "running",
        "owned": True,
        "instance_id": "replacement-instance",
    }
    statuses = iter((old, replacement))

    monkeypatch.setattr(
        "notifications.broker_service.get_broker_status",
        lambda *_a, **_k: next(statuses),
    )
    monkeypatch.setattr(
        "notifications.broker_service._request",
        lambda *_a, **kwargs: (202, {"instance_id": kwargs["payload"]["instance_id"]}),
    )

    result = stop_broker(config, apply=True, backend=MemoryTaskBackend())

    assert result["ok"] is False
    assert result["state"] == "replacement_instance_running"
    assert result["instance_id"] == "old-instance"


def test_port_occupied_by_unowned_listener_is_never_stopped(tmp_path):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    config = _config(tmp_path, listener.getsockname()[1])
    try:
        result = get_broker_status(config)
        assert result["state"] == "occupied_unowned"
        assert result["owned"] is False
        stopped = stop_broker(config, apply=True)
        assert stopped["ok"] is False
        assert listener.fileno() >= 0
    finally:
        listener.close()


def test_start_preview_does_not_spawn_or_provision_token(tmp_path, monkeypatch):
    monkeypatch.delenv("NOTIFICATIONS_TOKEN", raising=False)
    monkeypatch.delenv("NOTIFICATIONS_INGEST_TOKEN", raising=False)
    config = _config(tmp_path)

    result = start_broker(config, apply=False)

    assert result["ok"] is True and result["dry_run"] is True
    assert not config.effective_token_file.exists()


def test_real_process_host_start_and_verified_graceful_stop_use_only_temp_state(tmp_path, monkeypatch):
    token = "A" * 40
    token_path = tmp_path / "secrets" / "broker-token"
    token_path.parent.mkdir()
    token_path.write_text(token, encoding="ascii")
    monkeypatch.setenv("NOTIFICATIONS_TOKEN_FILE", str(token_path))
    monkeypatch.setenv("NOTIFICATIONS_TOKEN", token)
    monkeypatch.delenv("NOTIFICATIONS_INGEST_TOKEN", raising=False)
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    config = _config(tmp_path, port)
    backend = MemoryTaskBackend()

    try:
        started = start_broker(config, apply=True, backend=backend)
        assert started["ok"] is True and started["started"] is True, started
        status = get_broker_status(config, backend=backend)
        assert status["state"] == "running" and status["owned"] is True
        assert status["host"] == "127.0.0.1"
    finally:
        stopped = stop_broker(config, apply=True, backend=backend)
    assert stopped["ok"] is True and stopped["stopped"] is True
    assert get_broker_status(config, backend=backend)["state"] == "stopped"


def test_package_entry_points_and_help_registry_metadata_are_synchronized():
    module_root = Path(__file__).resolve().parents[1]
    repo_root = module_root.parents[1]
    package_text = (module_root / "pyproject.toml").read_text(encoding="utf-8")
    registry_path = repo_root / "modules" / "scripts_help" / "scripts_help" / "registry" / "registry.py"
    registry_tree = ast.parse(registry_path.read_text(encoding="utf-8"))
    registry_assignment = next(
        node for node in registry_tree.body if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", None) == "REGISTRY"
    )
    registry = ast.literal_eval(registry_assignment.value)
    notification_items = [
        item
        for category in registry.values()
        for item in category.get("items", [])
        if item.get("path") == "modules/notifications"
    ]
    broker_entry = next(item for item in notification_items if item["name"] == "scripts-notify-broker (module CLI)")

    assert 'version = "1.0.0"' in package_text
    assert 'scripts-notify-broker = "notifications.broker_cli:main"' in package_text
    assert broker_entry["version"] == "1.0.0"
    assert broker_entry["help_cmd"] == ["python", "-m", "notifications.broker_cli", "--help"]
    assert "pyotp>=2.9.0" in package_text


def test_task_scheduler_get_schema_maps_to_owned_definition_without_powershell(tmp_path, monkeypatch):
    config = _config(tmp_path)
    expected = build_task_spec(config, executable=Path("C:/Python/pythonw.exe"))
    backend = PowerShellTaskBackend(powershell="unused-powershell.exe")
    response = {
        "Installed": True,
        "TaskName": expected["task_name"],
        "Description": expected["description"],
        "Executable": expected["executable"],
        "Arguments": expected["arguments"],
        "WorkingDirectory": expected["working_directory"],
        "State": "Ready",
        "Trigger": expected["trigger"],
        "TriggerEnabled": expected["trigger_enabled"],
        "Principal": "InteractiveToken",
        "RunLevel": expected["run_level"],
        "Hidden": expected["hidden"],
        "MultipleInstances": expected["multiple_instances"],
        "RestartCount": expected["restart_count"],
        "RestartIntervalMinutes": expected["restart_interval_minutes"],
        "ExecutionTimeLimitMinutes": expected["execution_time_limit_minutes"],
        "ActionCount": expected["action_count"],
        "TriggerCount": expected["trigger_count"],
    }
    captured = {}

    def fake_run(source, payload):
        captured.update(source=source, payload=payload)
        return response

    monkeypatch.setattr(backend, "_run", fake_run)

    actual = backend.get(expected["task_name"])

    assert captured["payload"] == {"TaskName": expected["task_name"]}
    assert "Get-ScheduledTask" in captured["source"]
    assert _task_schema_matches(actual, expected)
    assert actual["state"] == "Ready"


def test_task_scheduler_register_and_remove_json_schemas_are_consistent(tmp_path, monkeypatch):
    config = _config(tmp_path)
    spec = build_task_spec(config, executable=Path("C:/Python/pythonw.exe"))
    backend = PowerShellTaskBackend(powershell="unused-powershell.exe")
    calls = []

    def fake_run(source, payload):
        calls.append((source, payload))
        return {"Success": True} if len(calls) == 1 else {"Removed": True, "Conflict": False}

    monkeypatch.setattr(backend, "_run", fake_run)

    assert backend.register(spec["task_name"], spec) is True
    assert backend.remove(spec["task_name"], spec) is True
    assert len(calls) == 2
    for source, payload in calls:
        assert payload == {**spec, "TaskName": spec["task_name"]}
        assert "TaskName = $in.TaskName" not in source  # Payload is bound as JSON, not source text.
        assert "Get-ScheduledTask" not in source or "Unregister-ScheduledTask" in source
    assert "New-ScheduledTaskAction" in calls[0][0]
    assert "-MultipleInstances IgnoreNew" in calls[0][0]
    assert "-ExecutionTimeLimit ([TimeSpan]::Zero)" in calls[0][0]
    assert "Unregister-ScheduledTask" in calls[1][0]


def _task_schema_matches(actual, expected):
    fields = (
        "task_name",
        "description",
        "executable",
        "arguments",
        "working_directory",
        "trigger",
        "trigger_enabled",
        "principal",
        "run_level",
        "hidden",
        "multiple_instances",
        "restart_count",
        "restart_interval_minutes",
        "execution_time_limit_minutes",
        "action_count",
        "trigger_count",
    )
    return all(actual.get(key) == expected[key] for key in fields)
