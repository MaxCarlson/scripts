"""Root pytest configuration ensuring local worktree source takes precedence."""

from __future__ import annotations

import os
import sys
import tempfile
import uuid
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


def resolve_llmd_tmp_root(
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Resolve the isolated LLMD test scratch root without falling back into the repository."""
    env = os.environ if environ is None else environ
    args = sys.argv[1:] if argv is None else argv
    configured = env.get("LLMD_TEST_TMP_ROOT", "").strip()
    if configured:
        base = Path(configured).expanduser().resolve()
    else:
        basetemp = _basetemp_from_argv(args)
        if basetemp is not None:
            base = (basetemp.expanduser().resolve() / "_llmd_tmp")
        else:
            base = (_default_designated_scratch_parent() / f"r-{os.getpid()}-{uuid.uuid4().hex[:6]}").resolve()
    worker_id = env.get("PYTEST_XDIST_WORKER", "master")
    if worker_id != "master" and base.name != worker_id:
        return base / worker_id
    return base


MODULE_ROOT = Path(__file__).resolve().parent
TMP_ROOT = resolve_llmd_tmp_root()
TMP_ROOT.mkdir(parents=True, exist_ok=True)
os.environ["LLMD_TEST_TMP_ROOT"] = str(TMP_ROOT)
os.environ["TMPDIR"] = str(TMP_ROOT)
os.environ["TEMP"] = str(TMP_ROOT)
os.environ["TMP"] = str(TMP_ROOT)

root_str = str(MODULE_ROOT)
for source_root in (MODULE_ROOT.parent, MODULE_ROOT):
    source_str = str(source_root)
    if source_root.is_dir():
        if source_str in sys.path:
            sys.path.remove(source_str)
        sys.path.insert(0, source_str)
