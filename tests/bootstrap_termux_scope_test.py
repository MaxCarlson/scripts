"""Shared bootstrap venv helpers: Termux-only pinning, safe recreation, dependency allowlist, dry-run."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COMMON = ROOT / "scripts_setup" / "venv_common.sh"
BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None, reason="bash not available")

TERMUX_ENV = {"PREFIX": "/data/data/com.termux/files/usr"}


def _bash(script: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    base = {"PATH": os.environ["PATH"]}
    base.update(env or {})
    return subprocess.run([BASH, "-c", script], env=base, capture_output=True, text=True)


def _source(tail: str, tmp_path: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return _bash(f'VENV_DIR="{tmp_path}/venv"\nsource "{COMMON}"\n{tail}', env)


def test_entry_points_share_the_helpers():
    for name in ("bootstrap.sh", "bootstrap_latest.sh"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert 'scripts_setup/venv_common.sh' in text, name
        assert "_create_venv" in text or name == "bootstrap_latest.sh"


def test_select_python_pins_system_python_on_termux(tmp_path):
    sysdir = tmp_path / "sys"
    sysdir.mkdir()
    (sysdir / "python3").write_text("#!/bin/sh\n")
    (sysdir / "python3").chmod(0o755)
    venv_bin = tmp_path / "venv" / "bin"
    venv_bin.mkdir(parents=True)
    (venv_bin / "python3").write_text("#!/bin/sh\n")
    (venv_bin / "python3").chmod(0o755)
    env = dict(TERMUX_ENV, PATH=f"{venv_bin}:{sysdir}:{os.environ['PATH']}")
    out = _source('_select_venv_python && echo "$SYS_PYTHON"', tmp_path, env)
    assert out.stdout.strip() == str(sysdir / "python3"), out.stderr


def test_select_python_keeps_plain_python3_elsewhere(tmp_path):
    sysdir = tmp_path / "sys"
    sysdir.mkdir()
    (sysdir / "python3").write_text("#!/bin/sh\n")
    (sysdir / "python3").chmod(0o755)
    env = {"PATH": f"{sysdir}:{os.environ['PATH']}", "PREFIX": "/usr", "TERMUX_VERSION": ""}
    out = _source('_select_venv_python && echo "$SYS_PYTHON $IS_TERMUX"', tmp_path, env)
    assert out.stdout.strip() == "python3 0", out.stderr


def _create_stubs(is_termux: str, with_uv: bool) -> str:
    stubs = 'python3() { echo "python3 $*"; }\n'
    if with_uv:
        stubs += 'uv() { echo "uv $*"; }\n'
    return stubs + f'IS_TERMUX={is_termux}\nSYS_PYTHON=/sys/bin/python3\n_create_venv\n'


def test_uv_pins_interpreter_on_termux(tmp_path):
    out = _source(_create_stubs("1", True), tmp_path)
    assert f"uv venv --seed --python /sys/bin/python3 {tmp_path}/venv" in out.stdout


def test_uv_keeps_previous_behavior_elsewhere(tmp_path):
    out = _source(_create_stubs("0", True), tmp_path)
    assert f"uv venv --seed {tmp_path}/venv" in out.stdout
    assert "--python" not in out.stdout


def test_failed_recreation_restores_original_venv(tmp_path):
    venv = tmp_path / "venv"
    venv.mkdir()
    (venv / "marker").write_text("working")
    out = _source("_create_venv() { mkdir -p \"$VENV_DIR\"; echo partial > \"$VENV_DIR/partial\"; return 1; }\n_recreate_venv", tmp_path)
    assert out.returncode == 1
    assert (venv / "marker").read_text() == "working"
    assert not (venv / "partial").exists()
    assert not list(tmp_path.glob("venv.replaced.*"))


def test_successful_recreation_replaces_and_cleans_up(tmp_path):
    venv = tmp_path / "venv"
    venv.mkdir()
    (venv / "marker").write_text("old")
    out = _source("_create_venv() { mkdir -p \"$VENV_DIR\"; echo new > \"$VENV_DIR/new\"; }\n_recreate_venv", tmp_path)
    assert out.returncode == 0, out.stderr
    assert (venv / "new").exists() and not (venv / "marker").exists()
    assert not list(tmp_path.glob("venv.replaced.*"))


def test_dependency_filter_only_accepts_allowlisted_requirers(tmp_path):
    pip_check = (
        "matplotlib 3.11.2 requires cycler, which is not installed.\n"
        "Pillow 12.0 requires pyparsing, which is not installed.\n"
        "evil 1.0 requires badpkg, which is not installed.\n"
        "cryptography 51.0 requires cffi, which is not installed.\n"
        "foo 1.0 has requirement bar>=2, but you have bar 1.0.\n"
        "reliq 0.0.48 is not supported on this platform\n"
    )
    out = _source(f"printf '%s' '{pip_check}' | _filter_termux_missing_deps", tmp_path)
    assert out.stdout.split() == ["cffi", "cycler", "pyparsing"], out.stderr


def test_bootstrap_latest_dry_run_does_not_create_venv(tmp_path):
    shutil.copy(ROOT / "bootstrap_latest.sh", tmp_path / "bootstrap_latest.sh")
    (tmp_path / "scripts_setup").mkdir()
    shutil.copy(COMMON, tmp_path / "scripts_setup" / "venv_common.sh")
    result = subprocess.run(
        [BASH, str(tmp_path / "bootstrap_latest.sh"), "--dry-run"],
        env={"PATH": os.environ["PATH"]}, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "[DRY RUN]" in result.stdout
    assert not (tmp_path / ".venv").exists()
