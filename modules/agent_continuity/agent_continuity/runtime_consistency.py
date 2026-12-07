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
from typing import Any, Mapping, Sequence
from urllib.parse import urlparse
from urllib.request import url2pathname

from .identifiers import now_utc_iso

CRITICAL_RUNTIME_MODULES: tuple[str, ...] = (
    "agent_continuity",
    "agent_continuity.native_bootstrap",
    "agent_continuity.dispatcher",
    "agent_continuity.dispatcher_cli",
    "agent_continuity.runtime_discovery",
    "agent_continuity.workspace_ownership",
    "agent_continuity.workspace_adapters",
    "agent_continuity.workspace_lifecycle",
    "agent_continuity.interactive",
    "agent_continuity.runtime_consistency",
    "agent_continuity.workflows",
    "agent_continuity.environment",
    "agent_continuity.deployment_compatibility",
    "agent_continuity.service",
)

_DIST_METADATA_FILES: tuple[str, ...] = (
    "METADATA",
    "RECORD",
    "WHEEL",
    "direct_url.json",
    "entry_points.txt",
    "INSTALLER",
    "top_level.txt",
)

_RUNTIME_GENERATION_KEYS: tuple[str, ...] = (
    "package_version",
    "dist_version",
    "install_mode",
    "package_origin",
    "dist_info_fingerprint",
    "source_fingerprint",
    "executable",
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


def _file_url_to_path(url: str) -> Path | None:
    parsed = urlparse(url)
    if parsed.scheme.lower() != "file":
        return None
    raw_path = url2pathname(parsed.path)
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        raw_path = f"//{parsed.netloc}{raw_path}"
    if not raw_path:
        return None
    return Path(raw_path).resolve(strict=False)


def _compute_dist_info_fingerprint(dist: Any) -> str | None:
    dist_path = getattr(dist, "_path", None)
    if dist_path is None:
        return None
    p = Path(dist_path)
    try:
        if p.is_dir():
            digest = hashlib.sha256()
            digest.update(f"dir:{p.name}\n".encode("utf-8"))
            found_any = False
            for name in _DIST_METADATA_FILES:
                candidate = p / name
                if candidate.is_file():
                    found_any = True
                    content = candidate.read_bytes()
                    digest.update(f"{name}\0{len(content)}\0".encode("utf-8"))
                    digest.update(content)
                    digest.update(b"\n")
            if found_any:
                return digest.hexdigest()
            return None
        if p.is_file():
            content = p.read_bytes()
            digest = hashlib.sha256()
            digest.update(f"file:{p.name}\0{len(content)}\0".encode("utf-8"))
            digest.update(content)
            return digest.hexdigest()
        return None
    except OSError:
        return None


def _inspect_distribution_state(
    package_origin: Path | None = None,
) -> tuple[str | None, dict[str, Any] | None, str | None, list[str]]:
    importlib.invalidate_caches()
    provenance_issues: list[str] = []
    try:
        matches = [
            d
            for d in importlib_metadata.distributions()
            if (d.metadata.get("Name") or "").strip().lower().replace("_", "-") == "agent-continuity"
        ]
    except Exception:
        matches = []

    if len(matches) > 1:
        provenance_issues.append("multiple_distributions")

    try:
        dist = importlib_metadata.distribution("agent-continuity")
    except importlib_metadata.PackageNotFoundError:
        return None, None, None, provenance_issues
    except Exception:
        return None, None, None, provenance_issues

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

    dist_info_fp = _compute_dist_info_fingerprint(dist)

    if package_origin is not None:
        resolved_origin = package_origin.resolve(strict=False)
        is_editable = bool(
            isinstance(direct_url, dict)
            and isinstance(direct_url.get("dir_info"), dict)
            and direct_url["dir_info"].get("editable")
        )
        if is_editable:
            url = direct_url.get("url") if isinstance(direct_url, dict) else None
            editable_root = _file_url_to_path(url) if isinstance(url, str) else None
            if editable_root is None:
                provenance_issues.append("ambiguous_editable_origin")
            elif not resolved_origin.is_relative_to(editable_root):
                provenance_issues.append("editable_origin_mismatch")
        elif dist_version is not None:
            origin_matched = False
            located_exists = False
            try:
                located = dist.locate_file("agent_continuity/__init__.py")
            except Exception:
                located = None
            if located is not None:
                located_path = Path(str(located)).resolve(strict=False)
                if located_path.exists():
                    located_exists = True
                    origin_matched = located_path == resolved_origin
            if located_exists:
                if not origin_matched:
                    provenance_issues.append("installed_origin_mismatch")
            else:
                dist_path = getattr(dist, "_path", None)
                if dist_path is not None:
                    site_root = Path(dist_path).resolve(strict=False).parent
                    if not resolved_origin.is_relative_to(site_root):
                        provenance_issues.append("installed_origin_mismatch")
                else:
                    provenance_issues.append("installed_origin_mismatch")

    return dist_version, direct_url, dist_info_fp, provenance_issues


def _read_distribution_state() -> tuple[str | None, dict[str, Any] | None, str | None]:
    dist_version, direct_url, dist_info_fp, _ = _inspect_distribution_state()
    return dist_version, direct_url, dist_info_fp


def compute_package_source_fingerprint(package_dir: Path) -> str | None:
    """Compute a deterministic content-identity SHA-256 fingerprint of Python source files under *package_dir*."""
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
            content = file_path.read_bytes()
            digest.update(f"{rel_path}\0{len(content)}\0".encode("utf-8"))
            digest.update(content)
            digest.update(b"\n")
    except OSError:
        return None
    return digest.hexdigest()


def resolve_target_python(fallback_executable: Path | None = None) -> Path:
    """Resolve the target Python executable for fresh-runtime probes and handoffs.

    ``LLMD_WORKER_PYTHON`` is read from the process environment (inherited at
    process startup, not refreshed externally). When set to a non-empty value,
    it never silently falls back to *fallback_executable* or ``sys.executable``;
    an invalid or missing path is returned as-is so callers fail closed.
    """
    override = os.environ.get(_WORKER_PYTHON_ENV, "").strip()
    if override:
        return Path(override).expanduser().resolve(strict=False)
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
    """Compare *snapshot* against current on-disk package, metadata, provenance, and worker pointer."""
    reasons: list[str] = []
    if not snapshot.package_origin.exists():
        reasons.append("package_origin_missing")

    current_source_fp = compute_package_source_fingerprint(snapshot.package_dir)
    if not current_source_fp or not snapshot.source_fingerprint:
        reasons.append("source_fingerprint_unavailable")
    elif current_source_fp != snapshot.source_fingerprint:
        reasons.append("source_fingerprint_changed")

    current_dist_version, current_direct_url, current_dist_info_fp, provenance_issues = (
        _inspect_distribution_state(package_origin=snapshot.package_origin)
    )
    if current_dist_version != snapshot.dist_version:
        reasons.append("dist_version_changed")
    if current_direct_url != snapshot.direct_url:
        reasons.append("direct_url_changed")
    if current_dist_version is not None or snapshot.dist_version is not None:
        if not current_dist_info_fp or not snapshot.dist_info_fingerprint:
            reasons.append("dist_info_fingerprint_unavailable")
        elif current_dist_info_fp != snapshot.dist_info_fingerprint:
            reasons.append("dist_info_changed")
    elif current_dist_info_fp != snapshot.dist_info_fingerprint:
        reasons.append("dist_info_changed")

    if current_dist_version is not None and current_dist_version != snapshot.package_version:
        reasons.append("version_mismatch")
    for issue in provenance_issues:
        if issue not in reasons:
            reasons.append(issue)

    current_worker_env = os.environ.get(_WORKER_PYTHON_ENV, "").strip() or None
    if current_worker_env != snapshot.worker_python_env:
        reasons.append("worker_python_env_changed")

    target_python = resolve_target_python(snapshot.executable)
    if not target_python.exists() or not target_python.is_file():
        if current_worker_env is not None:
            reasons.append("invalid_worker_python_override")
        else:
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

    package_origin = Path(agent_continuity.__file__).resolve()
    source_fingerprint = compute_package_source_fingerprint(package_origin.parent)
    dist_version, direct_url, dist_info_fp, provenance_issues = _inspect_distribution_state(
        package_origin=package_origin
    )
    install_mode = "wheel_or_standard"
    if isinstance(direct_url, dict) and isinstance(direct_url.get("dir_info"), dict):
        if direct_url["dir_info"].get("editable"):
            install_mode = "editable"
    elif dist_version is None:
        install_mode = "uninstalled_or_source"

    pkg_version = str(agent_continuity.__version__)
    version_mismatch = bool(dist_version is not None and dist_version != pkg_version)
    if version_mismatch and "version_mismatch" not in provenance_issues:
        provenance_issues.append("version_mismatch")
    if not source_fingerprint and "source_fingerprint_unavailable" not in provenance_issues:
        provenance_issues.append("source_fingerprint_unavailable")
    if dist_version is not None and not dist_info_fp and "dist_info_fingerprint_unavailable" not in provenance_issues:
        provenance_issues.append("dist_info_fingerprint_unavailable")

    worker_python_env = os.environ.get(_WORKER_PYTHON_ENV, "").strip() or None
    worker_python_valid: bool | None = None
    if worker_python_env is not None:
        worker_candidate = Path(worker_python_env).expanduser()
        worker_python_valid = worker_candidate.exists() and worker_candidate.is_file()
        if not worker_python_valid:
            provenance_issues.append("invalid_worker_python_override")

    installed_runtime_qualified = bool(
        len(missing) == 0 and len(provenance_issues) == 0 and dist_version is not None
    )
    if len(missing) == 0 and len(provenance_issues) == 0:
        runtime_qualification = "installed" if dist_version is not None else "source_only"
    else:
        runtime_qualification = "inconsistent"

    return {
        "ok": len(missing) == 0 and len(provenance_issues) == 0,
        "package_version": pkg_version,
        "dist_version": dist_version,
        "version_mismatch": version_mismatch,
        "install_mode": install_mode,
        "installed_runtime_qualified": installed_runtime_qualified,
        "runtime_qualification": runtime_qualification,
        "provenance_issues": provenance_issues,
        "package_origin": str(package_origin),
        "direct_url": direct_url,
        "dist_info_fingerprint": dist_info_fp,
        "source_fingerprint": source_fingerprint,
        "executable": str(Path(sys.executable).resolve()),
        "worker_python_env": worker_python_env,
        "worker_python_valid": worker_python_valid,
        "loaded_modules": loaded,
        "failed_modules": missing,
    }


def extract_runtime_generation(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Extract the immutable runtime-generation fields bound across probe and handoff."""
    return {key: payload.get(key) for key in _RUNTIME_GENERATION_KEYS}


def verify_runtime_generation(
    expected: Mapping[str, Any],
    actual: Mapping[str, Any],
) -> tuple[bool, tuple[str, ...]]:
    """Compare *actual* probe payload against *expected*, failing closed on missing evidence."""
    mismatches: list[str] = []
    required_str_keys = (
        "package_version",
        "install_mode",
        "package_origin",
        "source_fingerprint",
        "executable",
    )
    for key in required_str_keys:
        exp_val = expected.get(key)
        act_val = actual.get(key)
        if (
            not isinstance(exp_val, str)
            or not exp_val.strip()
            or not isinstance(act_val, str)
            or not act_val.strip()
        ):
            mismatches.append(f"{key}_unavailable")
        elif act_val != exp_val:
            mismatches.append(key)

    installed_expected = (
        expected.get("install_mode") != "uninstalled_or_source"
        or expected.get("dist_version") is not None
    )
    installed_actual = (
        actual.get("install_mode") != "uninstalled_or_source"
        or actual.get("dist_version") is not None
    )
    if installed_expected or installed_actual:
        for key in ("dist_version", "dist_info_fingerprint"):
            exp_val = expected.get(key)
            act_val = actual.get(key)
            if (
                not isinstance(exp_val, str)
                or not exp_val.strip()
                or not isinstance(act_val, str)
                or not act_val.strip()
            ):
                mismatches.append(f"{key}_unavailable")
            elif act_val != exp_val:
                mismatches.append(key)
    elif actual.get("dist_info_fingerprint") != expected.get("dist_info_fingerprint"):
        mismatches.append("dist_info_fingerprint")

    return not mismatches, tuple(mismatches)


def probe_fresh_runtime(
    target_python: Path,
    *,
    timeout: float = 15.0,
    require_installed: bool = False,
) -> FreshRuntimeProbeResult:
    """Spawn a fresh Python subprocess to verify critical LLMD imports and provenance before handoff."""
    if not target_python.exists() or not target_python.is_file():
        return FreshRuntimeProbeResult(
            ok=False,
            target_python=target_python,
            diagnostic=f"Target Python executable does not exist or is not a file: {target_python}",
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

    issues = list(payload.get("provenance_issues") or ()) if isinstance(payload, dict) else []
    if isinstance(payload, dict) and payload.get("version_mismatch") and "version_mismatch" not in issues:
        issues.append("version_mismatch")
    if isinstance(payload, dict):
        src_fp = payload.get("source_fingerprint")
        if (not isinstance(src_fp, str) or not src_fp.strip()) and "source_fingerprint_unavailable" not in issues:
            issues.append("source_fingerprint_unavailable")
        is_installed_payload = (
            require_installed
            or payload.get("dist_version") is not None
            or payload.get("install_mode") != "uninstalled_or_source"
        )
        if require_installed and (
            payload.get("dist_version") is None or payload.get("install_mode") == "uninstalled_or_source"
        ):
            issues.append("installed_runtime_required")
        elif is_installed_payload:
            dist_fp = payload.get("dist_info_fingerprint")
            if (
                (not isinstance(dist_fp, str) or not dist_fp.strip())
                and "dist_info_fingerprint_unavailable" not in issues
            ):
                issues.append("dist_info_fingerprint_unavailable")

    if proc.returncode != 0 or not isinstance(payload, dict) or not payload.get("ok") or issues:
        failed = payload.get("failed_modules") if isinstance(payload, dict) else None
        parts: list[str] = []
        if failed:
            parts.append("; ".join(f"{item.get('module')}: {item.get('error')}" for item in failed))
        if issues:
            parts.append("provenance issues: " + ", ".join(str(item) for item in issues))
        if not parts:
            if stderr:
                parts.append(stderr.splitlines()[-1])
            elif stdout:
                parts.append(stdout.splitlines()[-1])
            else:
                parts.append(f"exit code {proc.returncode}")
        detail = "; ".join(parts)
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
