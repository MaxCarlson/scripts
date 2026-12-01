"""Preview-first lifecycle controls for the local notification broker host."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Protocol

from notifications.broker_host import BrokerHostConfig, SERVICE_ID, _pid_is_running, _read_instance_record
from notifications.config import ensure_shared_token, read_shared_token

TASK_NAME = "ScriptsNotificationsBrokerHost"
TASK_DESCRIPTION = "Scripts Notifications authenticated loopback broker (managed by scripts-notify-broker)."
TASK_OWNER_MARKER = "scripts-notify-broker"
CONTROL_TIMEOUT_SECONDS = 2.0
STARTUP_TIMEOUT_SECONDS = 8.0
SHUTDOWN_TIMEOUT_SECONDS = 8.0
MAX_CONTROL_RESPONSE_BYTES = 4096


def _record_pid_is_running(record: dict[str, Any] | None) -> bool:
    if not record:
        return False
    try:
        pid = int(record.get("pid", 0))
    except (TypeError, ValueError):
        return False
    return _pid_is_running(pid)


class TaskBackendError(RuntimeError):
    pass


class TaskBackend(Protocol):
    def get(self, task_name: str) -> dict[str, Any] | None: ...
    def register(self, task_name: str, spec: dict[str, Any]) -> bool: ...
    def remove(self, task_name: str, spec: dict[str, Any]) -> bool: ...


def _windowless_python() -> Path:
    executable = Path(sys.executable).resolve()
    if os.name != "nt":
        return executable
    if executable.name.lower() == "pythonw.exe":
        return executable
    sibling = executable.with_name("pythonw.exe")
    if sibling.is_file():
        return sibling
    discovered = shutil.which("pythonw.exe")
    if discovered:
        return Path(discovered).resolve()
    raise TaskBackendError("pythonw.exe is required so the broker never opens a console window")


def build_task_spec(config: BrokerHostConfig, executable: Path | None = None) -> dict[str, Any]:
    python = executable or _windowless_python()
    arguments = subprocess.list2cmdline(
        [
            "-m",
            "notifications.broker_host",
            "run",
            "--host",
            config.host,
            "--port",
            str(config.port),
            "--db",
            str(config.db_path),
            "--token-file",
            str(config.effective_token_file),
            "--state-dir",
            str(config.effective_state_dir),
        ]
    )
    return {
        "task_name": TASK_NAME,
        "description": TASK_DESCRIPTION,
        "owner_marker": TASK_OWNER_MARKER,
        "executable": str(python),
        "arguments": arguments,
        "working_directory": str(Path(__file__).resolve().parent.parent),
        "trigger": "AtLogOn",
        "trigger_enabled": True,
        "principal": "InteractiveToken",
        "run_level": "Limited",
        "hidden": True,
        "multiple_instances": "IgnoreNew",
        "restart_count": 3,
        "restart_interval_minutes": 1,
        "execution_time_limit_minutes": 0,
        "action_count": 1,
        "trigger_count": 1,
    }


def _task_matches(current: dict[str, Any] | None, expected: dict[str, Any]) -> bool:
    if not current:
        return False
    return all(
        current.get(field) == expected.get(field)
        for field in (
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
    ) and TASK_OWNER_MARKER in str(current.get("description", ""))


class PowerShellTaskBackend:
    """Small, bounded Task Scheduler adapter; inputs are passed as JSON, never source-interpolated."""

    def __init__(self, powershell: str | None = None) -> None:
        self.powershell = powershell or shutil.which("powershell.exe") or shutil.which("pwsh.exe")
        if not self.powershell:
            raise TaskBackendError("PowerShell was not found on PATH")

    def _run(self, source: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            result = subprocess.run(
                [self.powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", source],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise TaskBackendError(f"Task Scheduler request failed: {type(exc).__name__}") from exc
        if result.returncode != 0:
            raise TaskBackendError("Task Scheduler request failed")
        try:
            return json.loads(result.stdout.strip().splitlines()[-1])
        except (IndexError, json.JSONDecodeError) as exc:
            raise TaskBackendError("Task Scheduler returned an invalid response") from exc

    def get(self, task_name: str) -> dict[str, Any] | None:
        source = r"""
$ErrorActionPreference = 'Stop'
$in = [Console]::In.ReadToEnd() | ConvertFrom-Json
try {
    $task = Get-ScheduledTask -TaskName $in.TaskName -ErrorAction Stop
    $action = $task.Actions | Select-Object -First 1
    $trigger = $task.Triggers | Select-Object -First 1
    $settings = $task.Settings
    $triggerName = if ($trigger.CimClass.CimClassName -match 'LogonTrigger$') { 'AtLogOn' } else { 'Other' }
    [PSCustomObject]@{
        Installed = $true
        TaskName = $task.TaskName
        Description = $task.Description
        Executable = $action.Execute
        Arguments = $action.Argument
        WorkingDirectory = $action.WorkingDirectory
        State = [string]$task.State
        Trigger = $triggerName
        TriggerEnabled = [bool]$trigger.Enabled
        Principal = [string]$task.Principal.LogonType
        RunLevel = [string]$task.Principal.RunLevel
        Hidden = [bool]$settings.Hidden
        MultipleInstances = [string]$settings.MultipleInstances
        ActionCount = @($task.Actions).Count
        TriggerCount = @($task.Triggers).Count
        RestartCount = [int]$settings.RestartCount
        RestartIntervalMinutes = [int][Math]::Round($settings.RestartInterval.TotalMinutes)
        ExecutionTimeLimitMinutes = [int][Math]::Round($settings.ExecutionTimeLimit.TotalMinutes)
    } | ConvertTo-Json -Compress
} catch {
    if ($_.FullyQualifiedErrorId -like 'NoMSFT_ScheduledTaskObjectsFound*') {
        [PSCustomObject]@{ Installed = $false } | ConvertTo-Json -Compress
    } else {
        [PSCustomObject]@{ Error = $_.Exception.GetType().Name } | ConvertTo-Json -Compress
    }
}
"""
        result = self._run(source, {"TaskName": task_name})
        if "Error" in result:
            raise TaskBackendError("Task Scheduler could not inspect the broker task")
        if not result.get("Installed"):
            return None
        return {
            "task_name": result.get("TaskName"),
            "description": result.get("Description"),
            "executable": result.get("Executable"),
            "arguments": result.get("Arguments"),
            "working_directory": result.get("WorkingDirectory"),
            "state": result.get("State"),
            "trigger": result.get("Trigger"),
            "trigger_enabled": result.get("TriggerEnabled"),
            "principal": result.get("Principal"),
            "run_level": result.get("RunLevel"),
            "hidden": result.get("Hidden"),
            "multiple_instances": result.get("MultipleInstances"),
            "restart_count": result.get("RestartCount"),
            "restart_interval_minutes": result.get("RestartIntervalMinutes"),
            "execution_time_limit_minutes": result.get("ExecutionTimeLimitMinutes"),
            "action_count": result.get("ActionCount"),
            "trigger_count": result.get("TriggerCount"),
        }

    def register(self, task_name: str, spec: dict[str, Any]) -> bool:
        source = r"""
$ErrorActionPreference = 'Stop'
$in = [Console]::In.ReadToEnd() | ConvertFrom-Json
$action = New-ScheduledTaskAction -Execute $in.Executable -Argument $in.Arguments -WorkingDirectory $in.WorkingDirectory
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet `
    -Hidden `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -RestartCount ([int]$in.RestartCount) `
    -RestartInterval (New-TimeSpan -Minutes ([int]$in.RestartIntervalMinutes)) `
    -ExecutionTimeLimit ([TimeSpan]::Zero)
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
try {
    Register-ScheduledTask -TaskName $in.TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description $in.Description -ErrorAction Stop | Out-Null
    [PSCustomObject]@{ Success = $true } | ConvertTo-Json -Compress
} catch {
    [PSCustomObject]@{ Success = $false; Error = $_.Exception.GetType().Name } | ConvertTo-Json -Compress
}
"""
        result = self._run(source, {**spec, "TaskName": task_name})
        if not result.get("Success"):
            raise TaskBackendError("Task Scheduler refused broker task registration")
        return True

    def remove(self, task_name: str, spec: dict[str, Any]) -> bool:
        source = r"""
$ErrorActionPreference = 'Stop'
$in = [Console]::In.ReadToEnd() | ConvertFrom-Json
try {
    $task = Get-ScheduledTask -TaskName $in.TaskName -ErrorAction Stop
    $action = $task.Actions | Select-Object -First 1
    $trigger = $task.Triggers | Select-Object -First 1
    $settings = $task.Settings
    $triggerName = if ($trigger.CimClass.CimClassName -match 'LogonTrigger$') { 'AtLogOn' } else { 'Other' }
    $matches = (
        $task.TaskName -eq $in.task_name -and
        $task.Description -eq $in.description -and
        $action.Execute -eq $in.executable -and
        $action.Argument -eq $in.arguments -and
        $action.WorkingDirectory -eq $in.working_directory -and
        $triggerName -eq $in.trigger -and
        [bool]$trigger.Enabled -eq [bool]$in.trigger_enabled -and
        [string]$task.Principal.LogonType -eq $in.principal -and
        [string]$task.Principal.RunLevel -eq $in.run_level -and
        [bool]$settings.Hidden -eq [bool]$in.hidden -and
        [string]$settings.MultipleInstances -eq $in.multiple_instances -and
        @($task.Actions).Count -eq [int]$in.action_count -and
        @($task.Triggers).Count -eq [int]$in.trigger_count -and
        [int]$settings.RestartCount -eq [int]$in.restart_count -and
        [int][Math]::Round($settings.RestartInterval.TotalMinutes) -eq [int]$in.restart_interval_minutes -and
        [int][Math]::Round($settings.ExecutionTimeLimit.TotalMinutes) -eq [int]$in.execution_time_limit_minutes
    )
    if (-not $matches) {
        [PSCustomObject]@{ Removed = $false; Conflict = $true } | ConvertTo-Json -Compress
        return
    }
    Unregister-ScheduledTask -TaskName $in.TaskName -Confirm:$false -ErrorAction Stop
    [PSCustomObject]@{ Removed = $true; Conflict = $false } | ConvertTo-Json -Compress
} catch {
    [PSCustomObject]@{ Removed = $false; Conflict = $false; Error = $_.Exception.GetType().Name } | ConvertTo-Json -Compress
}
"""
        result = self._run(source, {**spec, "TaskName": task_name})
        if result.get("Conflict"):
            raise TaskBackendError("Broker task changed after ownership inspection; refusing removal")
        if not result.get("Removed"):
            raise TaskBackendError("Task Scheduler refused broker task removal")
        return True


def install_broker_task(
    config: BrokerHostConfig,
    *,
    apply: bool = False,
    backend: TaskBackend | None = None,
) -> dict[str, Any]:
    """Preview or register a hidden, least-privilege logon host task."""
    try:
        effective_backend = backend or PowerShellTaskBackend()
        spec = build_task_spec(config)
        current = effective_backend.get(TASK_NAME)
        if current and not _task_matches(current, spec):
            return {"ok": False, "state": "unowned_task_conflict", "task_name": TASK_NAME}
        preview = {
            "ok": True,
            "action": "install_broker_task",
            "dry_run": not apply,
            "task_name": TASK_NAME,
            "task": spec,
            "already_installed": bool(current),
        }
        if not apply or current:
            return preview
        # Validate any configured credential before registering a task, but
        # defer secure provisioning until the host actually starts. This keeps
        # install/uninstall reversible and avoids leaving a token after a
        # failed scheduler registration.
        read_shared_token(config.effective_token_file)
        if not effective_backend.register(TASK_NAME, spec):
            return {"ok": False, "state": "registration_failed", "task_name": TASK_NAME}
        return {**preview, "dry_run": False, "installed": True}
    except Exception as exc:
        return {"ok": False, "state": "error", "error": str(exc)[:512]}


def uninstall_broker_task(
    config: BrokerHostConfig,
    *,
    apply: bool = False,
    backend: TaskBackend | None = None,
) -> dict[str, Any]:
    """Preview or remove only the exact task definition managed by this module."""
    try:
        effective_backend = backend or PowerShellTaskBackend()
        expected = build_task_spec(config)
        current = effective_backend.get(TASK_NAME)
        if not current:
            return {
                "ok": True,
                "action": "uninstall_broker_task",
                "dry_run": not apply,
                "task_name": TASK_NAME,
                "already_absent": True,
            }
        if not _task_matches(current, expected):
            return {"ok": False, "state": "unowned_task_conflict", "task_name": TASK_NAME}
        if not apply:
            return {
                "ok": True,
                "action": "uninstall_broker_task",
                "dry_run": True,
                "task_name": TASK_NAME,
            }
        if not effective_backend.remove(TASK_NAME, expected):
            return {"ok": False, "state": "removal_failed", "task_name": TASK_NAME}
        return {
            "ok": True,
            "action": "uninstall_broker_task",
            "dry_run": False,
            "uninstalled": True,
            "task_name": TASK_NAME,
        }
    except Exception as exc:
        return {"ok": False, "state": "error", "error": str(exc)[:512]}


def _request(
    host: str,
    port: int,
    token: str,
    path: str,
    *,
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    url = f"http://{host}:{port}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST" if data is not None else "GET",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=CONTROL_TIMEOUT_SECONDS) as response:
            body = response.read(MAX_CONTROL_RESPONSE_BYTES + 1)
            if len(body) > MAX_CONTROL_RESPONSE_BYTES:
                return response.status, {}
            try:
                result = json.loads(body) if body else {}
            except json.JSONDecodeError:
                result = {}
            return response.status, result if isinstance(result, dict) else {}
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(MAX_CONTROL_RESPONSE_BYTES + 1)
            result = json.loads(body) if len(body) <= MAX_CONTROL_RESPONSE_BYTES else {}
        except Exception:
            result = {}
        return exc.code, result if isinstance(result, dict) else {}
    except (OSError, TimeoutError, urllib.error.URLError):
        return 0, {}


def _listener_open(host: str, port: int) -> bool:
    """Probe occupancy by temporary exclusive bind without contacting an unknown listener."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        probe.bind((host, port))
        return False
    except OSError:
        # Permission and unexpected socket errors fail closed. A caller must not
        # stop or replace a listener that it could not inspect.
        return True
    finally:
        probe.close()


def get_broker_status(
    config: BrokerHostConfig | None = None,
    *,
    backend: TaskBackend | None = None,
    include_task: bool = True,
) -> dict[str, Any]:
    """Inspect the owned process identity, loopback health, and task registration."""
    config = config or BrokerHostConfig.from_environment()
    try:
        record = _read_instance_record(config.instance_path)
    except RuntimeError as exc:
        record = None
        metadata_error = str(exc)
    else:
        metadata_error = None
    listener = _listener_open(config.host, config.port)
    token_error = None
    try:
        token = read_shared_token(config.effective_token_file)
    except Exception as exc:
        token = None
        token_error = type(exc).__name__
    managed_code = 0
    managed: dict[str, Any] = {}
    health_code = 0
    health: dict[str, Any] = {}
    if listener and token:
        managed_code, managed = _request(config.host, config.port, token, "/api/v1/managed/status")
        if managed_code == 200:
            health_code, health = _request(config.host, config.port, token, "/api/v1/health")
    owned = bool(
        record
        and listener
        and managed_code == 200
        and record.get("service") == SERVICE_ID
        and record.get("instance_id") == managed.get("instance_id")
        and record.get("pid") == managed.get("pid")
        and record.get("host") == managed.get("host") == config.host
        and record.get("port") == managed.get("port") == config.port
        and _record_pid_is_running(record)
    )
    if owned and health_code == 200 and health.get("status") == "healthy":
        process_state = "running"
    elif listener:
        process_state = "occupied_unowned"
    elif _record_pid_is_running(record):
        process_state = "process_unverified"
    elif record:
        process_state = "stale_metadata"
    else:
        process_state = "stopped"

    if include_task:
        try:
            task_backend = backend or PowerShellTaskBackend()
            task = task_backend.get(TASK_NAME)
            if task is None:
                task_state = "not_installed"
            elif _task_matches(task, build_task_spec(config)):
                task_state = str(task.get("state") or "registered")
            else:
                task_state = "unowned_task_conflict"
        except Exception as exc:
            task = None
            task_state = "unknown"
            task_error = str(exc)[:256]
        else:
            task_error = None
    else:
        task = None
        task_state = "not_checked"
        task_error = None
    return {
        "ok": process_state != "occupied_unowned" and process_state != "process_unverified",
        "service": SERVICE_ID,
        "state": process_state,
        "owned": owned,
        "host": config.host,
        "port": config.port,
        "instance_id": record.get("instance_id") if owned else None,
        "pid": record.get("pid") if owned else None,
        "started_at": record.get("started_at") if owned else None,
        "health": health if owned and health_code == 200 else None,
        "task_name": TASK_NAME,
        "task_state": task_state,
        "task": task,
        "task_error": task_error,
        "metadata_error": metadata_error,
        "token_available": token is not None,
        "token_error": token_error,
    }


def health_broker(config: BrokerHostConfig | None = None) -> dict[str, Any]:
    """Return a read-only host and storage health result."""
    status_result = get_broker_status(config, include_task=False)
    if status_result["state"] != "running":
        return {"ok": False, "state": status_result["state"], "service": SERVICE_ID}
    health = status_result.get("health") or {}
    return {
        "ok": health.get("status") == "healthy",
        "state": "healthy" if health.get("status") == "healthy" else "degraded",
        "service": SERVICE_ID,
        "schema_version": health.get("schema_version"),
    }


def _host_arguments(config: BrokerHostConfig) -> list[str]:
    return [
        "-m", "notifications.broker_host", "run",
        "--host", config.host,
        "--port", str(config.port),
        "--db", str(config.db_path),
        "--token-file", str(config.effective_token_file),
        "--state-dir", str(config.effective_state_dir),
    ]


def start_broker(
    config: BrokerHostConfig | None = None,
    *,
    apply: bool = False,
    backend: TaskBackend | None = None,
) -> dict[str, Any]:
    """Preview or start a windowless broker process; never adopt or stop a foreign listener."""
    config = config or BrokerHostConfig.from_environment()
    executable = _windowless_python()
    preview = {
        "ok": True,
        "action": "start_broker",
        "dry_run": not apply,
        "host": config.host,
        "port": config.port,
        "executable": str(executable),
        "arguments": subprocess.list2cmdline(_host_arguments(config)),
        "working_directory": str(Path(__file__).resolve().parent.parent),
    }
    if not apply:
        return preview

    try:
        current = get_broker_status(config, backend=backend, include_task=False)
        if current["state"] == "running":
            return {
                **preview,
                "dry_run": False,
                "started": False,
                "already_running": True,
                "instance_id": current["instance_id"],
            }
        if current["state"] in {"occupied_unowned", "process_unverified"}:
            return {
                "ok": False,
                "state": current["state"],
                "error": "Refusing to replace or stop an unverified process",
            }
        ensure_shared_token(config.effective_token_file)
        config.effective_state_dir.mkdir(parents=True, exist_ok=True)
        from notifications.config import _secure_path

        _secure_path(config.effective_state_dir)
        flags = 0
        startupinfo = None
        if os.name == "nt":
            flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(
                subprocess, "CREATE_NO_WINDOW", 0x08000000
            )
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0
        process = subprocess.Popen(
            [str(executable), *_host_arguments(config)],
            cwd=str(Path(__file__).resolve().parent.parent),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=flags,
            startupinfo=startupinfo,
            start_new_session=(os.name != "nt"),
        )

        deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            current = get_broker_status(config, backend=backend, include_task=False)
            if current["state"] == "running":
                return {**preview, "dry_run": False, "started": True, "instance_id": current["instance_id"]}
            # The child reserves the socket before Uvicorn finishes startup. An
            # occupied but unauthenticated port during this bounded wait may be
            # that exact child; only report failure if it exits or times out.
            # The pre-spawn probe still refuses any already occupied port.
            if process.poll() is not None:
                return {
                    "ok": False,
                    "state": "startup_failed",
                    "error": "Broker process exited before its authenticated health check",
                }
            time.sleep(0.15)
        return {
            "ok": False,
            "state": "startup_timeout",
            "error": "Broker did not pass its authenticated health check before timeout",
        }
    except Exception as exc:
        return {"ok": False, "state": "error", "error": str(exc)[:512]}


def stop_broker(
    config: BrokerHostConfig | None = None,
    *,
    apply: bool = False,
    backend: TaskBackend | None = None,
) -> dict[str, Any]:
    """Preview or request graceful shutdown of only the verified broker instance."""
    config = config or BrokerHostConfig.from_environment()
    current = get_broker_status(config, backend=backend)
    preview = {
        "ok": True,
        "action": "stop_broker",
        "dry_run": not apply,
        "state": current["state"],
        "instance_id": current.get("instance_id"),
        "host": config.host,
        "port": config.port,
    }
    if not apply:
        return preview
    if current["state"] == "stopped":
        return {**preview, "dry_run": False, "stopped": False, "already_stopped": True}
    if current["state"] != "running" or not current.get("owned"):
        return {"ok": False, "state": current["state"], "error": "Refusing to stop an unverified process"}
    token = read_shared_token(config.effective_token_file)
    if not token:
        return {"ok": False, "state": "authentication_unavailable", "error": "Shared broker token is unavailable"}
    code, response = _request(
        config.host,
        config.port,
        token,
        "/api/v1/managed/shutdown",
        payload={"instance_id": current["instance_id"]},
    )
    if code != 202 or response.get("instance_id") != current["instance_id"]:
        return {"ok": False, "state": "shutdown_rejected", "error": "Verified broker did not accept graceful shutdown"}
    deadline = time.monotonic() + SHUTDOWN_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        latest = get_broker_status(config, backend=backend, include_task=False)
        if latest["state"] == "stopped":
            return {**preview, "dry_run": False, "stopped": True}
        if latest.get("instance_id") not in {None, current["instance_id"]}:
            return {
                **preview,
                "ok": False,
                "dry_run": False,
                "state": "replacement_instance_running",
                "stopped": False,
                "error": "A different broker instance appeared during shutdown; it was not stopped",
            }
        time.sleep(0.15)
    return {
        **preview,
        "ok": False,
        "dry_run": False,
        "state": "shutdown_timeout",
        "stopped": False,
        "error": "Broker did not stop before timeout; no process was force-terminated",
    }
