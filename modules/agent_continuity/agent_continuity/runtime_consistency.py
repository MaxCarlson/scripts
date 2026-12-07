"""Runtime generation tracking, drift detection, and fresh-runtime handoff for LLMD."""

from __future__ import annotations

import dataclasses
import hashlib
import importlib
import importlib.metadata as importlib_metadata
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence

from .identifiers import now_utc_iso

CRITICAL_RUNTIME_MODULES: tuple[str, ...] = (
    "agent_continuity",
    "agent_continuity.native_bootstrap",
    "agent_continuity.dispatcher",
    "agent_continuity.dispatcher_cli",
    "agent_continuity.runtime_discovery",
    "agent_continuity.workspace_ownership",
    "agent_continuity.interactive",
    "agent_continuity.runtime_consistency",
)

_WORKER_PYTHON_ENV = "LLMD_WORKER_PYTHON"
_HANDOFF_DEPTH_ENV = "LLMD_RUNTIME_HANDOFF_DEPTH"
_MAX_HANDOFF_DEPTH = 5


@dataclasses.dataclass(frozen=True)
class RuntimeSnapshot:
    """Immutable snapshot of the on-disk and in-memory runtime at process startup."""

    package_version: str
    dist_version: str | None
    package_dir: Path
    package_origin: Path
    direct_url: dict[str, Any] | None
    dist_info_fingerprint: str | None
    source_fingerprint: str | None
    executable: Path
    worker_python_env: str | None
    captured_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "package_version": self.package_version,
            "dist_version": self.dist_version,
            "package_dir": str(self.package_dir),
            "package_origin": str(self.package_origin),
            "direct_url": self.direct_url,
            "dist_info_fingerprint": self.dist_info_fingerprint,
            "source_fingerprint": self.source_fingerprint,
            "executable": str(self.executable),
            "worker_python_env": self.worker_python_env,
            "captured_at": self.captured_at,
        }


@dataclasses.dataclass(frozen=True)
class RuntimeDriftReport:
    """Result of comparing the startup RuntimeSnapshot against current on-disk state."""

    drifted: bool
    reasons: tuple[str, ...]
    current_dist_version: str | None
    current_source_fingerprint: str | None
    current_dist_info_fingerprint: str | None
    target_python: Path

    def to_dict(self) -> dict[str, Any]:
        return {
            "drifted": self.drifted,
            "reasons": list(self.reasons),
            "current_dist_version": self.current_dist_version,
            "current_source_fingerprint": self.current_source_fingerprint,
            "current_dist_info_fingerprint": self.current_dist_info_fingerprint,
            "target_python": str(self.target_python),
        }


@dataclasses.dataclass(frozen=True)
class FreshRuntimeProbeResult:
    """Result of verifying a fresh Python runtime before handing off a transition."""

    ok: bool
    target_python: Path
    payload: dict[str, Any] | None = None
    diagnostic: str | None = None


def _read_distribution_state() -> tuple[str | None, dict[str, Any] | None, str | None]:
    importlib.invalidate_caches()
    try:
        dist = importlib_metadata.distribution("agent-continuity")
    except importlib_metadata.PackageNotFoundError:
        return None, None, None
    except Exception:
        return None, None, None

    dist_version = getattr(dist, "version", None)
    direct_url: dict[str, Any] | None = None
    try:
        raw_du = dist.read_text("direct_url.json")
        if raw_du:
            parsed = json.loads(raw_du)
            if isinstance(parsed, dict):
                direct_url = parsed
    except Exception:
        direct_url = None

    dist_info_fp: str | None = None
    try:
        dist_path = getattr(dist, "_path", None)
        if dist_path is not None:
            p = Path(dist_path)
            st = p.stat()
            dist_info_fp = f"{p.name}:{st.st_mtime_ns}"
    except Exception:
        dist_info_fp = None

    return dist_version, direct_url, dist_info_fp


def compute_package_source_fingerprint(package_dir: Path) -> str | None:
    """Compute a deterministic fingerprint of Python source files under *package_dir*."""
    if not package_dir.is_dir():
        return None
    digest = hashlib.sha256()
    try:
        entries = sorted(
            (p.relative_to(package_dir).as_posix(), p)
            for p in package_dir.rglob("*.py")
            if "__pycache__" not in p.parts
        )
        if not entries:
            return None
        for rel_path, file_path in entries:
            st = file_path.stat()
            digest.update(f"{rel_path}\0{st.st_size}\0{st.st_mtime_ns}\n".encode("utf-8"))
    except OSError:
        return None
    return digest.hexdigest()


def resolve_target_python(fallback_executable: Path | None = None) -> Path:
    """Resolve the target Python executable for fresh-runtime probes and handoffs."""
    override = os.environ.get(_WORKER_PYTHON_ENV, "").strip()
    if override:
        candidate = Path(override).expanduser()
        if candidate.exists():
            return candidate.resolve()
    if fallback_executable is not None:
        return fallback_executable
    return Path(sys.executable).resolve()


def capture_runtime_snapshot() -> RuntimeSnapshot:
    """Capture the current process's package version, origin, and on-disk fingerprint."""
    import agent_continuity

    package_origin = Path(agent_continuity.__file__).resolve()
    package_dir = package_origin.parent
    dist_version, direct_url, dist_info_fp = _read_distribution_state()
    return RuntimeSnapshot(
        package_version=str(agent_continuity.__version__),
        dist_version=dist_version,
        package_dir=package_dir,
        package_origin=package_origin,
        direct_url=direct_url,
        dist_info_fingerprint=dist_info_fp,
        source_fingerprint=compute_package_source_fingerprint(package_dir),
        executable=Path(sys.executable).resolve(),
        worker_python_env=os.environ.get(_WORKER_PYTHON_ENV, "").strip() or None,
        captured_at=now_utc_iso(),
    )


def detect_runtime_drift(snapshot: RuntimeSnapshot) -> RuntimeDriftReport:
    """Compare *snapshot* against current on-disk package, metadata, and worker pointer."""
    reasons: list[str] = []
    if not snapshot.package_origin.exists():
        reasons.append("package_origin_missing")

    current_source_fp = compute_package_source_fingerprint(snapshot.package_dir)
    if current_source_fp != snapshot.source_fingerprint:
        reasons.append("source_fingerprint_changed")

    current_dist_version, current_direct_url, current_dist_info_fp = _read_distribution_state()
    if current_dist_version != snapshot.dist_version:
        reasons.append("dist_version_changed")
    if current_direct_url != snapshot.direct_url:
        reasons.append("direct_url_changed")
    if current_dist_info_fp != snapshot.dist_info_fingerprint:
        reasons.append("dist_info_changed")

    current_worker_env = os.environ.get(_WORKER_PYTHON_ENV, "").strip() or None
    if current_worker_env != snapshot.worker_python_env:
        reasons.append("worker_python_env_changed")

    target_python = resolve_target_python(snapshot.executable)
    if not target_python.exists():
        reasons.append("target_python_missing")

    return RuntimeDriftReport(
        drifted=bool(reasons),
        reasons=tuple(reasons),
        current_dist_version=current_dist_version,
        current_source_fingerprint=current_source_fp,
        current_dist_info_fingerprint=current_dist_info_fp,
        target_python=target_python,
    )


def build_runtime_probe_payload() -> dict[str, Any]:
    """Import all critical runtime modules and return structured provenance diagnostics."""
    loaded: list[str] = []
    missing: list[dict[str, str]] = []
    for mod_name in CRITICAL_RUNTIME_MODULES:
        try:
            importlib.import_module(mod_name)
            loaded.append(mod_name)
        except Exception as exc:
            missing.append({"module": mod_name, "error": f"{type(exc).__name__}: {exc}"})

    import agent_continuity

    dist_version, direct_url, dist_info_fp = _read_distribution_state()
    install_mode = "wheel_or_standard"
    if isinstance(direct_url, dict) and isinstance(direct_url.get("dir_info"), dict):
        if direct_url["dir_info"].get("editable"):
            install_mode = "editable"
    elif dist_version is None:
        install_mode = "uninstalled_or_source"

    pkg_version = str(agent_continuity.__version__)
    return {
        "ok": len(missing) == 0,
        "package_version": pkg_version,
        "dist_version": dist_version,
        "version_mismatch": bool(dist_version is not None and dist_version != pkg_version),
        "install_mode": install_mode,
        "package_origin": str(Path(agent_continuity.__file__).resolve()),
        "direct_url": direct_url,
        "dist_info_fingerprint": dist_info_fp,
        "executable": str(Path(sys.executable).resolve()),
        "loaded_modules": loaded,
        "failed_modules": missing,
    }


def probe_fresh_runtime(target_python: Path, *, timeout: float = 15.0) -> FreshRuntimeProbeResult:
    """Spawn a fresh Python subprocess to verify critical LLMD imports before handoff."""
    if not target_python.exists():
        return FreshRuntimeProbeResult(
            ok=False,
            target_python=target_python,
            diagnostic=f"Target Python executable does not exist: {target_python}",
        )
    cmd = [str(target_python), "-m", "agent_continuity.dispatcher_cli", "--runtime-probe"]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return FreshRuntimeProbeResult(
            ok=False,
            target_python=target_python,
            diagnostic=f"Fresh runtime probe failed to execute ({type(exc).__name__}: {exc}).",
        )

    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    try:
        payload = json.loads(stdout) if stdout else None
    except json.JSONDecodeError:
        payload = None

    if proc.returncode != 0 or not isinstance(payload, dict) or not payload.get("ok"):
        failed = payload.get("failed_modules") if isinstance(payload, dict) else None
        detail = ""
        if failed:
            detail = "; ".join(f"{item.get('module')}: {item.get('error')}" for item in failed)
        elif stderr:
            detail = stderr.splitlines()[-1]
        elif stdout:
            detail = stdout.splitlines()[-1]
        else:
            detail = f"exit code {proc.returncode}"
        return FreshRuntimeProbeResult(
            ok=False,
            target_python=target_python,
            payload=payload if isinstance(payload, dict) else None,
            diagnostic=f"Fresh runtime verification failed ({detail}).",
        )

    return FreshRuntimeProbeResult(ok=True, target_python=target_python, payload=payload)


def current_handoff_depth() -> int:
    raw = os.environ.get(_HANDOFF_DEPTH_ENV, "0").strip()
    try:
        return max(0, int(raw))
    except ValueError:
        return 0


def run_post_exit_handoff(
    target_python: Path,
    *,
    home_dir: Path,
    payload: dict[str, Any],
    stdin_text: str | None,
) -> subprocess.CompletedProcess[str]:
    """Execute `post-exit-handoff` in a fresh Python process using *target_python*."""
    depth = current_handoff_depth()
    if depth >= _MAX_HANDOFF_DEPTH:
        raise RuntimeError(
            f"Exceeded maximum fresh-runtime handoff depth ({_MAX_HANDOFF_DEPTH}); aborting to prevent a loop."
        )
    cmd: list[str] = [
        str(target_python),
        "-m",
        "agent_continuity.dispatcher_cli",
        "-H",
        str(home_dir),
        "post-exit-handoff",
        "--payload-json",
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
    ]
    child_env = dict(os.environ)
    child_env[_HANDOFF_DEPTH_ENV] = str(depth + 1)
    if stdin_text is None:
        return subprocess.run(cmd, env=child_env, text=True, check=False)
    return subprocess.run(
        cmd,
        env=child_env,
        input=stdin_text,
        capture_output=True,
        text=True,
        check=False,
    )
