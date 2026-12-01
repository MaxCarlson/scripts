"""Bounded, loopback-only production ASGI host for notification ingestion."""

from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import logging
import os
import secrets
import socket
import subprocess
import sys
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from fastapi import Depends, FastAPI, HTTPException, Request, status
from notifications.config import default_db_path, default_token_path, ensure_shared_token, _secure_path
from notifications.ingest import _read_bounded_json, create_ingest_app
from notifications.outbox import OutboxLock
from notifications.storage import StorageEngine

logger = logging.getLogger(__name__)
SERVICE_ID = "scripts-notifications-broker"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 1236
MAX_CONCURRENCY = 32
MAX_REQUESTS_PER_PROCESS = 20_000
KEEPALIVE_SECONDS = 5
GRACEFUL_SHUTDOWN_SECONDS = 8
SOCKET_BACKLOG = 64
BROKER_RESTART_EXIT_CODE = 75


@dataclass(frozen=True, slots=True)
class BrokerHostConfig:
    db_path: Path
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    token_file: Path | None = None
    state_dir: Path | None = None

    def __post_init__(self) -> None:
        if self.host != DEFAULT_HOST:
            raise ValueError(f"Notification broker host must be loopback-only at {DEFAULT_HOST}")
        if not isinstance(self.port, int) or not 1 <= self.port <= 65535:
            raise ValueError("Notification broker port must be between 1 and 65535")
        object.__setattr__(self, "db_path", Path(self.db_path).expanduser().resolve())
        if self.token_file is not None:
            object.__setattr__(self, "token_file", Path(self.token_file).expanduser().resolve())
        if self.state_dir is not None:
            object.__setattr__(self, "state_dir", Path(self.state_dir).expanduser().resolve())

    @classmethod
    def from_environment(cls) -> BrokerHostConfig:
        host = os.environ.get("NOTIFICATIONS_BROKER_HOST", DEFAULT_HOST)
        raw_port = os.environ.get("NOTIFICATIONS_BROKER_PORT", str(DEFAULT_PORT))
        try:
            port = int(raw_port)
        except ValueError as exc:
            raise ValueError("NOTIFICATIONS_BROKER_PORT must be an integer") from exc
        db_path = Path(os.environ.get("NOTIFICATIONS_DB_PATH", default_db_path()))
        token_file = (
            Path(os.environ["NOTIFICATIONS_TOKEN_FILE"])
            if os.environ.get("NOTIFICATIONS_TOKEN_FILE")
            else default_token_path()
        )
        state_dir = Path(
            os.environ.get(
                "NOTIFICATIONS_BROKER_STATE_DIR",
                Path.home() / ".scripts" / "notifications" / "broker",
            )
        )
        return cls(db_path=db_path, host=host, port=port, token_file=token_file, state_dir=state_dir)

    @property
    def effective_token_file(self) -> Path:
        return self.token_file or default_token_path()

    @property
    def effective_state_dir(self) -> Path:
        return self.state_dir or (Path.home() / ".scripts" / "notifications" / "broker")

    @property
    def instance_path(self) -> Path:
        return self.effective_state_dir / "broker-instance.json"

    @property
    def lock_path(self) -> Path:
        return self.effective_state_dir / ".broker-host.lock"

    @property
    def log_path(self) -> Path:
        return self.effective_state_dir / "broker.log"


def create_managed_app(
    storage: StorageEngine,
    *,
    auth_token: str,
    instance_id: str,
    host: str,
    port: int,
    request_shutdown: Callable[[str], None],
    agent_lifecycle_delivery: Any = None,
    agent_lifecycle_validator: Any = None,
) -> FastAPI:
    """Add authenticated ownership controls around the existing ingest app."""
    if not auth_token:
        raise ValueError("auth_token must be provided for managed broker app")
    if host != DEFAULT_HOST:
        raise ValueError(f"Notification broker host must be loopback-only at {DEFAULT_HOST}")
    if not instance_id or len(instance_id) > 128:
        raise ValueError("instance_id must be a non-empty bounded identifier")

    app = create_ingest_app(
        storage,
        auth_token=auth_token,
        default_providers=["windows"],
        agent_lifecycle_delivery=agent_lifecycle_delivery,
        agent_lifecycle_validator=agent_lifecycle_validator,
    )

    def verify_managed_auth(request: Request) -> None:
        auth_header = request.headers.get("authorization", "")
        if not auth_header.startswith("Bearer "):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
        provided = auth_header[7:].strip()
        if not hmac.compare_digest(provided.encode("utf-8"), auth_token.encode("utf-8")):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid authentication token")

    @app.get("/api/v1/managed/status")
    async def managed_status(_auth: None = Depends(verify_managed_auth)) -> dict[str, Any]:
        return {
            "service": SERVICE_ID,
            "instance_id": instance_id,
            "pid": os.getpid(),
            "host": host,
            "port": port,
        }

    @app.post("/api/v1/managed/shutdown", status_code=status.HTTP_202_ACCEPTED)
    async def managed_shutdown(request: Request, _auth: None = Depends(verify_managed_auth)) -> dict[str, Any]:
        try:
            body = await _read_bounded_json(request, 1024)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid shutdown request") from exc
        if not isinstance(body, dict) or body.get("instance_id") != instance_id:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Broker instance identity mismatch")
        request_shutdown(instance_id)
        return {"ok": True, "status": "shutdown_requested", "instance_id": instance_id}

    return app


def _read_instance_record(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Broker instance record is unreadable: {type(exc).__name__}") from exc
    if not isinstance(value, dict) or value.get("service") != SERVICE_ID:
        raise RuntimeError("Refusing to replace an unrecognized broker instance record")
    return value


def _write_instance_record(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _secure_path(path.parent)
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    try:
        temporary.write_text(json.dumps(record, separators=(",", ":")), encoding="utf-8")
        _secure_path(temporary)
        os.replace(temporary, path)
        _secure_path(path)
    finally:
        temporary.unlink(missing_ok=True)


def _pid_is_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            error = ctypes.get_last_error()
            if error == 5:  # ERROR_ACCESS_DENIED: conservatively assume the PID may still be live.
                return True
            if error == 87:  # ERROR_INVALID_PARAMETER: no process with this PID.
                return False
            return True  # Unknown inspection errors fail closed.
        try:
            result = kernel32.WaitForSingleObject(handle, 0)
            if result == 0x00000102:  # WAIT_TIMEOUT: process has not exited.
                return True
            if result == 0:  # WAIT_OBJECT_0: process has exited.
                return False
            return True  # Unknown handle result fails closed.
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _bind_loopback(host: str, port: int) -> socket.socket:
    """Reserve one exclusive IPv4 loopback socket or fail without affecting its owner."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind((host, port))
        listener.listen(SOCKET_BACKLOG)
        listener.setblocking(False)
        return listener
    except OSError as exc:
        listener.close()
        if getattr(exc, "errno", None) in {10048, 98, 48} or getattr(exc, "winerror", None) == 10048:
            raise RuntimeError(f"Port {port} is occupied; no process was stopped or replaced") from exc
        raise


def _worker_exit_code(server: Any, *, managed_shutdown: bool = False) -> int:
    """Return a distinct status when Uvicorn stopped only because its request cap fired."""
    if managed_shutdown or server.should_exit:
        return 0
    if not server.started:
        return 1
    if server.server_state.total_requests >= MAX_REQUESTS_PER_PROCESS:
        return BROKER_RESTART_EXIT_CODE
    return 1


def _supervise_workers(run_worker: Callable[[str], int]) -> int:
    """Restart a fresh bounded worker after request-cap exit; stop on graceful shutdown."""
    while True:
        instance_id = secrets.token_urlsafe(24)
        exit_code = run_worker(instance_id)
        if exit_code != BROKER_RESTART_EXIT_CODE:
            return exit_code


def _worker_arguments(config: BrokerHostConfig, instance_id: str, supervisor_pid: int) -> list[str]:
    return [
        "-m", "notifications.broker_host", "run",
        "--host", config.host,
        "--port", str(config.port),
        "--db", str(config.db_path),
        "--token-file", str(config.effective_token_file),
        "--state-dir", str(config.effective_state_dir),
        "--worker-instance-id", instance_id,
        "--supervisor-pid", str(supervisor_pid),
    ]


def _log_supervisor_event(config: BrokerHostConfig, level: int, message: str) -> None:
    """Write only between worker processes so Windows log rotation has one owner."""
    handler = RotatingFileHandler(
        config.log_path, maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8"
    )
    try:
        _secure_path(config.log_path)
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        handler.handle(logger.makeRecord(logger.name, level, "", 0, message, (), None))
        handler.flush()
    finally:
        handler.close()


def _run_worker_process(config: BrokerHostConfig, instance_id: str) -> int:
    _log_supervisor_event(config, logging.INFO, f"Starting broker worker {instance_id}")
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
        [sys.executable, *_worker_arguments(config, instance_id, os.getpid())],
        cwd=str(Path(__file__).resolve().parent.parent),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=flags,
        startupinfo=startupinfo,
    )
    exit_code = process.wait()
    try:
        latest = _read_instance_record(config.instance_path)
    except RuntimeError:
        latest = None
    if latest and latest.get("instance_id") == instance_id and latest.get("pid") == process.pid:
        config.instance_path.unlink(missing_ok=True)
    _log_supervisor_event(config, logging.INFO, f"Broker worker {instance_id} exited with status {exit_code}")
    return exit_code


def _watch_supervisor(server: Any, supervisor_pid: int) -> tuple[threading.Event, threading.Thread, Any] | None:
    """Keep a Windows worker from outliving its owning supervisor process."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(0x00100000, False, supervisor_pid)  # SYNCHRONIZE
    if not handle:
        raise OSError(ctypes.get_last_error(), "Could not verify broker supervisor process")
    stop = threading.Event()

    def watch() -> None:
        while not stop.is_set():
            result = kernel32.WaitForSingleObject(handle, 500)
            if result == 0:  # WAIT_OBJECT_0: the exact supervisor process exited
                server.should_exit = True
                return
            if result != 0x00000102:  # WAIT_TIMEOUT
                server.should_exit = True
                return

    thread = threading.Thread(target=watch, name="notifications-broker-owner-watch", daemon=True)
    thread.start()
    return stop, thread, handle


def run_broker_worker(config: BrokerHostConfig, instance_id: str, supervisor_pid: int) -> int:
    """Serve one request-bounded broker process; the supervisor owns all restarts."""
    import uvicorn

    token = ensure_shared_token(config.effective_token_file)
    previous = _read_instance_record(config.instance_path)
    if previous:
        try:
            previous_pid = int(previous.get("pid", 0))
        except (TypeError, ValueError):
            raise RuntimeError("Refusing to replace invalid broker process identity")
        if _pid_is_running(previous_pid):
            raise RuntimeError("A recorded broker process is still running; refusing a second worker")
        config.instance_path.unlink(missing_ok=True)
    listener = _bind_loopback(config.host, config.port)
    record = {
        "service": SERVICE_ID,
        "instance_id": instance_id,
        "pid": os.getpid(),
        "host": config.host,
        "port": config.port,
        "started_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    }
    log_handler: RotatingFileHandler | None = None
    storage: StorageEngine | None = None
    owner_watch: tuple[threading.Event, threading.Thread, Any] | None = None
    try:
        _write_instance_record(config.instance_path, record)
        log_handler = RotatingFileHandler(
            config.log_path, maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8"
        )
        _secure_path(config.log_path)
        logging.basicConfig(
            level=logging.INFO,
            handlers=[log_handler],
            format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            force=True,
        )
        server_holder: dict[str, uvicorn.Server] = {}
        managed_shutdown = False

        def request_shutdown(requested_id: str) -> None:
            nonlocal managed_shutdown
            server = server_holder.get("server")
            if server is not None and requested_id == instance_id:
                managed_shutdown = True
                asyncio.get_running_loop().call_later(
                    GRACEFUL_SHUTDOWN_SECONDS / 20, setattr, server, "should_exit", True
                )

        storage = StorageEngine(config.db_path)
        storage.migrate()
        app = create_managed_app(
            storage,
            auth_token=token,
            instance_id=instance_id,
            host=config.host,
            port=config.port,
            request_shutdown=request_shutdown,
        )
        uvicorn_config = uvicorn.Config(
            app,
            host=config.host,
            port=config.port,
            log_config=None,
            access_log=False,
            server_header=False,
            limit_concurrency=MAX_CONCURRENCY,
            limit_max_requests=MAX_REQUESTS_PER_PROCESS,
            timeout_keep_alive=KEEPALIVE_SECONDS,
            timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS,
            backlog=SOCKET_BACKLOG,
        )
        server = uvicorn.Server(uvicorn_config)
        server_holder["server"] = server
        owner_watch = _watch_supervisor(server, supervisor_pid)
        logger.info("Starting loopback notification broker on %s:%s", config.host, config.port)
        server.run(sockets=[listener])
        return _worker_exit_code(server, managed_shutdown=managed_shutdown)
    except Exception:
        logger.exception("Notification broker worker stopped after an error")
        return 1
    finally:
        if owner_watch is not None:
            stop_watch, watch_thread, owner_handle = owner_watch
            stop_watch.set()
            watch_thread.join(timeout=1.0)
            import ctypes

            ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(owner_handle)
        listener.close()
        if storage is not None:
            storage.close()
        if log_handler is not None:
            log_handler.flush()
            log_handler.close()
        try:
            latest = _read_instance_record(config.instance_path)
        except RuntimeError:
            latest = None
        if latest and latest.get("instance_id") == instance_id and latest.get("pid") == os.getpid():
            config.instance_path.unlink(missing_ok=True)


def run_broker(config: BrokerHostConfig | None = None) -> int:
    """Own the broker lock and supervise request-bounded, independently identified workers."""
    config = config or BrokerHostConfig.from_environment()
    ensure_shared_token(config.effective_token_file)
    state_dir = config.effective_state_dir
    state_dir.mkdir(parents=True, exist_ok=True)
    _secure_path(state_dir)

    with OutboxLock(config.lock_path):
        previous = _read_instance_record(config.instance_path)
        if previous:
            try:
                previous_pid = int(previous.get("pid", 0))
            except (TypeError, ValueError):
                raise RuntimeError("Refusing to replace invalid broker process identity")
            if _pid_is_running(previous_pid):
                raise RuntimeError(
                    "A broker process recorded in this state directory is still running; refusing a second host"
                )
            config.instance_path.unlink(missing_ok=True)

        try:
            _log_supervisor_event(
                config, logging.INFO,
                f"Starting loopback notification broker supervisor on {config.host}:{config.port}",
            )
            result = _supervise_workers(lambda instance_id: _run_worker_process(config, instance_id))
            _log_supervisor_event(
                config, logging.INFO, f"Notification broker supervisor stopped with status {result}"
            )
            return result
        except Exception:
            _log_supervisor_event(
                config, logging.ERROR, "Notification broker supervisor stopped after an error"
            )
            return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="scripts-notify-broker-host", add_help=False)
    subparsers = parser.add_subparsers(dest="command", required=True)
    run = subparsers.add_parser("run")
    run.add_argument("--host", default=None)
    run.add_argument("--port", type=int, default=None)
    run.add_argument("--db", default=None)
    run.add_argument("--token-file", default=None)
    run.add_argument("--state-dir", default=None)
    run.add_argument("--worker-instance-id", help=argparse.SUPPRESS)
    run.add_argument("--supervisor-pid", type=int, help=argparse.SUPPRESS)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "run":
        current = BrokerHostConfig.from_environment()
        try:
            config = BrokerHostConfig(
                db_path=Path(args.db) if args.db else current.db_path,
                host=args.host or current.host,
                port=args.port if args.port is not None else current.port,
                token_file=Path(args.token_file) if args.token_file else current.effective_token_file,
                state_dir=Path(args.state_dir) if args.state_dir else current.effective_state_dir,
            )
            if args.worker_instance_id is not None:
                if not args.worker_instance_id or len(args.worker_instance_id) > 128:
                    raise ValueError("Worker instance identity must be non-empty and bounded")
                if args.supervisor_pid is None or args.supervisor_pid <= 0:
                    raise ValueError("Worker supervisor identity is required")
                return run_broker_worker(config, args.worker_instance_id, args.supervisor_pid)
            return run_broker(config)
        except Exception as exc:
            logger.error("Broker host could not start: %s", type(exc).__name__)
            return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
