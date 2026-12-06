"""Root pytest configuration ensuring local worktree source takes precedence."""

from __future__ import annotations

import os
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path


def _basetemp_from_argv(argv: Sequence[str]) -> Path | None:
    for index, token in enumerate(argv):
        if token.startswith("--basetemp="):
            raw = token.split("=", 1)[1].strip()
            return Path(raw) if raw else None
        if token == "--basetemp" and index + 1 < len(argv):
            raw = argv[index + 1].strip()
            return Path(raw) if raw else None
    return None


def _default_designated_scratch_parent() -> Path:
    if os.name == "nt":
        for drive in ("E:\\", "C:\\"):
            if Path(drive).exists():
                return Path(drive) / "scratch" / "llmd"
    return Path(tempfile.gettempdir()) / "llmd-scratch"


_CALLER_ENV_TMP_ROOT = os.environ.get("LLMD_TEST_TMP_ROOT", "").strip()


def resolve_llmd_tmp_root(
    basetemp: str | Path | None = None,
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Resolve an isolated per-invocation LLMD test scratch root without falling back into the repository."""
    args = sys.argv[1:] if argv is None else argv
    if environ is not None:
        configured = environ.get("LLMD_TEST_TMP_ROOT", "").strip()
        worker_id = environ.get("PYTEST_XDIST_WORKER", "master")
    else:
        configured = os.environ.get("LLMD_TEST_TMP_ROOT", "").strip() or _CALLER_ENV_TMP_ROOT
        worker_id = os.environ.get("PYTEST_XDIST_WORKER", "master")
    if configured:
        base = Path(configured).expanduser().resolve()
    else:
        parsed_bt = Path(basetemp).expanduser().resolve() if basetemp else _basetemp_from_argv(args)
        if parsed_bt is not None:
            resolved_bt = parsed_bt.expanduser().resolve()
            # Keep custom fixtures in a sibling directory so pytest's basetemp cleanup cannot erase them.
            base = resolved_bt.parent / f"{resolved_bt.name}_llmd_tmp"
        else:
            parent = _default_designated_scratch_parent()
            parent.mkdir(parents=True, exist_ok=True)
            base = Path(tempfile.mkdtemp(prefix=f"r-{os.getpid()}-", dir=parent)).resolve()
    if worker_id != "master" and base.name != worker_id:
        return base / worker_id
    return base


def pytest_configure(config: object) -> None:
    """Bind both pytest tmp_path and LLMD scratch root per invocation without import-time side effects."""
    option = getattr(config, "option", None)
    raw_basetemp = getattr(option, "basetemp", None) if option is not None else None
    resolved = resolve_llmd_tmp_root(basetemp=raw_basetemp)
    resolved.mkdir(parents=True, exist_ok=True)
    config._llmd_saved_env = {key: os.environ.get(key) for key in ("TMPDIR", "TEMP", "TMP")}  # type: ignore[attr-defined]
    config._llmd_tmp_root = resolved  # type: ignore[attr-defined]
    for key in ("TMPDIR", "TEMP", "TMP"):
        os.environ[key] = str(resolved)
    if option is not None and not raw_basetemp:
        option.basetemp = str(resolved / "pytest")


def pytest_unconfigure(config: object) -> None:
    """Restore temporary environment variables modified during pytest_configure."""
    saved = getattr(config, "_llmd_saved_env", None)
    if not isinstance(saved, dict):
        return
    for key, prior in saved.items():
        if prior is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = prior


MODULE_ROOT = Path(__file__).resolve().parent

root_str = str(MODULE_ROOT)
for source_root in (MODULE_ROOT.parent, MODULE_ROOT):
    source_str = str(source_root)
    if source_root.is_dir():
        if source_str in sys.path:
            sys.path.remove(source_str)
        sys.path.insert(0, source_str)
