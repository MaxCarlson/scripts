"""Cross-process, wheel-entry-point, and failure-recovery tests for LLMD runtime version consistency."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
import zipfile
from io import StringIO
from pathlib import Path

import pytest

from agent_continuity import __version__
from agent_continuity import runtime_consistency as rc
from agent_continuity.dispatcher import DispatcherService
from agent_continuity.dispatcher_cli import (
    _RUNTIME_SNAPSHOT,
    _run_post_exit_menu,
    build_parser,
    dispatch,
)
from agent_continuity.service import ContinuityService


def _seed_slot(
    tmp_path: Path,
    *,
    gui: str = "LLM-Dispatcher",
    name: str = "agent-one",
    provider: str = "codex",
    session_id: str = "01a23283-9ab0-7c83-ad39-c70b0540da9f",
    cwd: Path | None = None,
) -> tuple[DispatcherService, dict]:
    home = tmp_path / "llmd_home"
    work_dir = Path(cwd) if cwd is not None else (tmp_path / "workspace")
    work_dir.mkdir(parents=True, exist_ok=True)
    continuity = ContinuityService(home)
    dispatcher = DispatcherService(continuity)
    dispatcher.create_gui(gui, apply=True)
    dispatcher.create_slot(gui=gui, name=name, apply=True)
    dispatcher.attach_session(
        gui=gui,
        name=name,
        provider=provider,
        session_id=session_id,
        cwd=str(work_dir),
        apply=True,
    )
    slot = dispatcher.get_slot(gui=gui, name=name)
    return dispatcher, slot


def _build_wheel_and_venv(tmp_path: Path) -> tuple[Path, Path, Path]:
    import shutil

    module_root = Path(__file__).resolve().parents[1]
    src_copy = tmp_path / "src_pkg"
    shutil.copytree(
        module_root,
        src_copy,
        ignore=shutil.ignore_patterns("__pycache__", "*.egg-info", "build", "dist", ".pytest_cache"),
    )
    wheel_dir = tmp_path / "wheels"
    wheel_dir.mkdir(parents=True, exist_ok=True)
    wheel_res = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            "--no-build-isolation",
            "-w",
            str(wheel_dir),
            str(src_copy),
        ],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )
    assert wheel_res.returncode == 0, wheel_res.stdout + wheel_res.stderr
    wheels = list(wheel_dir.glob("agent_continuity-*.whl"))
    assert len(wheels) == 1
    wheel_path = wheels[0]

    venv_dir = tmp_path / "venv"
    venv_res = subprocess.run(
        [sys.executable, "-m", "venv", "--system-site-packages", str(venv_dir)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )
    assert venv_res.returncode == 0, venv_res.stdout + venv_res.stderr
    venv_py = venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    install_res = subprocess.run(
        [str(venv_py), "-m", "pip", "install", "--no-deps", "--no-index", "--force-reinstall", str(wheel_path)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )
    assert install_res.returncode == 0, install_res.stdout + install_res.stderr
    llmd_exe = venv_dir / ("Scripts/llmd.exe" if os.name == "nt" else "bin/llmd")
    return wheel_path, venv_py, llmd_exe


def test_wheel_and_production_entrypoint_runtime_probe_and_doctor(tmp_path):
    if importlib.util.find_spec("setuptools") is None:
        pytest.skip("setuptools unavailable for offline wheel build")

    wheel_path, _venv_py, llmd_exe = _build_wheel_and_venv(tmp_path)
    with zipfile.ZipFile(wheel_path) as zf:
        names = set(zf.namelist())
    assert "agent_continuity/runtime_consistency.py" in names
    assert "agent_continuity/native_bootstrap.py" in names

    clean_env = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
    probe_res = subprocess.run(
        [str(llmd_exe), "--runtime-probe"],
        cwd=str(tmp_path),
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe_res.returncode == 0, probe_res.stdout + probe_res.stderr
    probe_payload = json.loads(probe_res.stdout)
    assert probe_payload["ok"] is True
    assert probe_payload["package_version"] == __version__
    assert probe_payload["dist_version"] == __version__
    assert probe_payload["version_mismatch"] is False
    assert probe_payload["install_mode"] == "wheel_or_standard"
    assert "agent_continuity.native_bootstrap" in probe_payload["loaded_modules"]
    assert "agent_continuity.runtime_consistency" in probe_payload["loaded_modules"]

    home = tmp_path / "llmd_home"
    doctor_res = subprocess.run(
        [str(llmd_exe), "-H", str(home), "-j", "doctor"],
        cwd=str(tmp_path),
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert doctor_res.returncode == 0, doctor_res.stdout + doctor_res.stderr
    doctor_payload = json.loads(doctor_res.stdout)
    assert doctor_payload["runtime"]["ok"] is True
    assert doctor_payload["runtime"]["package_version"] == __version__


def test_cross_process_long_running_wrapper_survives_source_mutation_and_switches_in_fresh_runtime(tmp_path):
    """Simulate a long-running wrapper across an on-disk package update without setuptools."""
    import shutil

    module_root = Path(__file__).resolve().parents[1]
    pkg_copy = tmp_path / "pkg_copy"
    shutil.copytree(module_root / "agent_continuity", pkg_copy / "agent_continuity")

    home = tmp_path / "llmd_home"
    work_dir = tmp_path / "workspace"
    work_dir.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    started_flag = tmp_path / "codex_started.flag"
    exit_flag = tmp_path / "codex_exit.flag"
    claude_ran_flag = tmp_path / "claude_ran.json"

    continuity = ContinuityService(home)
    dispatcher = DispatcherService(continuity)
    dispatcher.create_gui("LLM-Dispatcher", apply=True)
    dispatcher.create_slot(gui="LLM-Dispatcher", name="runtime-qualification", apply=True)
    dispatcher.attach_session(
        gui="LLM-Dispatcher",
        name="runtime-qualification",
        provider="codex",
        session_id="01a23283-9ab0-7c83-ad39-c70b0540da9f",
        cwd=str(work_dir),
        apply=True,
    )

    codex_script = bin_dir / "codex_stub.py"
    codex_script.write_text(
        (
            "import pathlib, sys, time\n"
            f"pathlib.Path({str(started_flag)!r}).write_text('started', encoding='utf-8')\n"
            f"flag = pathlib.Path({str(exit_flag)!r})\n"
            "deadline = time.monotonic() + 20.0\n"
            "while not flag.exists() and time.monotonic() < deadline:\n"
            "    time.sleep(0.05)\n"
            "sys.exit(0)\n"
        ),
        encoding="utf-8",
    )
    claude_script = bin_dir / "claude_stub.py"
    claude_script.write_text(
        (
            "import json, pathlib, sys\n"
            f"pathlib.Path({str(claude_ran_flag)!r}).write_text(json.dumps(sys.argv[1:]), encoding='utf-8')\n"
            "sys.exit(0)\n"
        ),
        encoding="utf-8",
    )
    if os.name == "nt":
        (bin_dir / "codex.cmd").write_text(f'@"{sys.executable}" "{codex_script}" %*\n', encoding="utf-8")
        (bin_dir / "codex.ps1").write_text(f'& "{sys.executable}" "{codex_script}" @args\nexit $LASTEXITCODE\n', encoding="utf-8")
        (bin_dir / "claude.cmd").write_text(f'@"{sys.executable}" "{claude_script}" %*\n', encoding="utf-8")
        (bin_dir / "claude.ps1").write_text(f'& "{sys.executable}" "{claude_script}" @args\nexit $LASTEXITCODE\n', encoding="utf-8")
    else:
        for name, target in (("codex", codex_script), ("claude", claude_script)):
            wrapper = bin_dir / name
            wrapper.write_text(f"#!/bin/sh\nexec '{sys.executable}' '{target}' \"$@\"\n", encoding="utf-8")
            wrapper.chmod(0o755)

    env = dict(os.environ)
    env["PYTHONPATH"] = f"{pkg_copy}{os.pathsep}{os.pathsep.join(sys.path)}"
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"

    driver_code = (
        "import subprocess, sys\n"
        "from io import StringIO\n"
        "from agent_continuity import runtime_consistency as rc\n"
        "from agent_continuity.dispatcher import DispatcherService\n"
        "from agent_continuity.dispatcher_cli import _RUNTIME_SNAPSHOT, _run_post_exit_menu\n"
        "from agent_continuity.service import ContinuityService\n"
        "snapshot = rc.capture_runtime_snapshot()\n"
        f"disp = DispatcherService(ContinuityService({str(home)!r}))\n"
        "slot = disp.get_slot(gui='LLM-Dispatcher', name='runtime-qualification')\n"
        "ident = (slot['current']['provider'], slot['current']['environment_id'], slot['current']['native_session_id'])\n"
        f"proc = subprocess.run(['pwsh', '-NoLogo', '-NoProfile', '-File', {str(bin_dir / 'codex.ps1')!r}] if sys.platform == 'win32' else [{str(bin_dir / 'codex')!r}], check=False)\n"
        "assert proc.returncode == 0\n"
        "token = _RUNTIME_SNAPSHOT.set(snapshot)\n"
        "try:\n"
        "    rc_code = _run_post_exit_menu(\n"
        "        disp, slot=slot, exited_session_identity=ident, provider='codex', opposite_provider='agy',\n"
        "        use_color=False, show_summary=False, input_stream=StringIO('4\\n3\\ny\\n'), output_stream=sys.stdout,\n"
        "        native_args=(), cwd_override=None, launcher_terminal_context=None,\n"
        "    )\n"
        "finally:\n"
        "    _RUNTIME_SNAPSHOT.reset(token)\n"
        "sys.exit(rc_code)\n"
    )

    proc = subprocess.Popen(
        [sys.executable, "-c", driver_code],
        cwd=str(work_dir),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 20.0
        while not started_flag.exists() and time.monotonic() < deadline:
            assert proc.poll() is None, f"llmd exited early: {proc.communicate()}"
            time.sleep(0.05)
        assert started_flag.exists(), "Codex stub never started"

        # Mutate the on-disk package while the wrapper process is running.
        init_file = pkg_copy / "agent_continuity" / "__init__.py"
        init_file.write_text(init_file.read_text(encoding="utf-8") + "\n# simulated runtime update\n", encoding="utf-8")

        exit_flag.write_text("go", encoding="utf-8")
        stdout, stderr = proc.communicate(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()

    assert proc.returncode in {0, 1}, f"STDOUT:\n{stdout}\nSTDERR:\n{stderr}"
    assert "Runtime update detected (source_fingerprint_changed)" in stdout
    assert "Launching runtime-qualification: claude" in stdout
    assert claude_ran_flag.exists(), f"Fresh-runtime switch never invoked Claude.\nSTDOUT:\n{stdout}\nSTDERR:\n{stderr}"


def test_cross_process_long_running_wrapper_survives_reinstall_and_switches_in_fresh_runtime(tmp_path):
    if importlib.util.find_spec("setuptools") is None:
        pytest.skip("setuptools unavailable for offline wheel build")

    wheel_path, venv_py, llmd_exe = _build_wheel_and_venv(tmp_path)
    home = tmp_path / "llmd_home"
    work_dir = tmp_path / "workspace"
    work_dir.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    started_flag = tmp_path / "codex_started.flag"
    exit_flag = tmp_path / "codex_exit.flag"
    claude_ran_flag = tmp_path / "claude_ran.json"

    continuity = ContinuityService(home)
    dispatcher = DispatcherService(continuity)
    dispatcher.create_gui("LLM-Dispatcher", apply=True)
    dispatcher.create_slot(gui="LLM-Dispatcher", name="runtime-qualification", apply=True)
    dispatcher.attach_session(
        gui="LLM-Dispatcher",
        name="runtime-qualification",
        provider="codex",
        session_id="01a23283-9ab0-7c83-ad39-c70b0540da9f",
        cwd=str(work_dir),
        apply=True,
    )

    codex_script = bin_dir / "codex_stub.py"
    codex_script.write_text(
        (
            "import pathlib, sys, time\n"
            f"pathlib.Path({str(started_flag)!r}).write_text('started', encoding='utf-8')\n"
            f"flag = pathlib.Path({str(exit_flag)!r})\n"
            "deadline = time.monotonic() + 20.0\n"
            "while not flag.exists() and time.monotonic() < deadline:\n"
            "    time.sleep(0.05)\n"
            "sys.exit(0)\n"
        ),
        encoding="utf-8",
    )
    claude_script = bin_dir / "claude_stub.py"
    claude_script.write_text(
        (
            "import json, pathlib, sys\n"
            f"pathlib.Path({str(claude_ran_flag)!r}).write_text(json.dumps(sys.argv[1:]), encoding='utf-8')\n"
            "sys.exit(0)\n"
        ),
        encoding="utf-8",
    )
    if os.name == "nt":
        (bin_dir / "codex.cmd").write_text(f'@"{venv_py}" "{codex_script}" %*\n', encoding="utf-8")
        (bin_dir / "codex.ps1").write_text(f'& "{venv_py}" "{codex_script}" @args\nexit $LASTEXITCODE\n', encoding="utf-8")
        (bin_dir / "claude.cmd").write_text(f'@"{venv_py}" "{claude_script}" %*\n', encoding="utf-8")
        (bin_dir / "claude.ps1").write_text(f'& "{venv_py}" "{claude_script}" @args\nexit $LASTEXITCODE\n', encoding="utf-8")
    else:
        for name, target in (("codex", codex_script), ("claude", claude_script)):
            wrapper = bin_dir / name
            wrapper.write_text(f"#!/bin/sh\nexec '{venv_py}' '{target}' \"$@\"\n", encoding="utf-8")
            wrapper.chmod(0o755)

    env = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"

    driver_code = (
        "import subprocess, sys\n"
        "from io import StringIO\n"
        "from agent_continuity import runtime_consistency as rc\n"
        "from agent_continuity.dispatcher import DispatcherService\n"
        "from agent_continuity.dispatcher_cli import _RUNTIME_SNAPSHOT, _run_post_exit_menu\n"
        "from agent_continuity.service import ContinuityService\n"
        "snapshot = rc.capture_runtime_snapshot()\n"
        f"disp = DispatcherService(ContinuityService({str(home)!r}))\n"
        "slot = disp.get_slot(gui='LLM-Dispatcher', name='runtime-qualification')\n"
        "ident = (slot['current']['provider'], slot['current']['environment_id'], slot['current']['native_session_id'])\n"
        f"proc = subprocess.run(['pwsh', '-NoLogo', '-NoProfile', '-File', {str(bin_dir / 'codex.ps1')!r}] if sys.platform == 'win32' else [{str(bin_dir / 'codex')!r}], check=False)\n"
        "assert proc.returncode == 0\n"
        "token = _RUNTIME_SNAPSHOT.set(snapshot)\n"
        "try:\n"
        "    rc_code = _run_post_exit_menu(\n"
        "        disp, slot=slot, exited_session_identity=ident, provider='codex', opposite_provider='agy',\n"
        "        use_color=False, show_summary=False, input_stream=StringIO('4\\n3\\ny\\n'), output_stream=sys.stdout,\n"
        "        native_args=(), cwd_override=None, launcher_terminal_context=None,\n"
        "    )\n"
        "finally:\n"
        "    _RUNTIME_SNAPSHOT.reset(token)\n"
        "sys.exit(rc_code)\n"
    )

    proc = subprocess.Popen(
        [str(venv_py), "-c", driver_code],
        cwd=str(work_dir),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 20.0
        while not started_flag.exists() and time.monotonic() < deadline:
            assert proc.poll() is None, f"llmd exited early: {proc.communicate()}"
            time.sleep(0.05)
        assert started_flag.exists(), "Codex stub never started"

        # Simulate an in-place package reinstall while the wrapper is running.
        reinstall = subprocess.run(
            [str(venv_py), "-m", "pip", "install", "--no-deps", "--no-index", "--force-reinstall", str(wheel_path)],
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            check=False,
        )
        assert reinstall.returncode == 0, reinstall.stdout + reinstall.stderr

        exit_flag.write_text("go", encoding="utf-8")
        stdout, stderr = proc.communicate(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()

    assert proc.returncode in {0, 1}, f"STDOUT:\n{stdout}\nSTDERR:\n{stderr}"
    assert "Runtime update detected" in stdout
    assert "Launching runtime-qualification: claude" in stdout
    assert claude_ran_flag.exists(), f"Fresh-runtime switch never invoked Claude.\nSTDOUT:\n{stdout}\nSTDERR:\n{stderr}"


@pytest.mark.parametrize(
    "source_provider,dest_provider",
    [
        ("codex", "agy"),
        ("codex", "claude"),
        ("agy", "codex"),
        ("agy", "claude"),
        ("claude", "codex"),
        ("claude", "agy"),
    ],
)
@pytest.mark.parametrize("reuse_session", [False, True])
def test_all_directed_provider_switches_fresh_and_reused_via_fresh_runtime_handoff(
    tmp_path, monkeypatch, source_provider, dest_provider, reuse_session
):
    seed_ids = {
        "codex": "01a23283-9ab0-7c83-ad39-c70b0540da9f",
        "agy": "b5e37cd8-1731-4e38-a65f-7ac044ca1ce4",
        "claude": "57c40733-d28c-4eeb-b651-602ffdb2b0be",
    }
    work_dir = tmp_path / "workspace"
    dispatcher, slot = _seed_slot(
        tmp_path,
        provider=source_provider,
        session_id=seed_ids[source_provider],
        cwd=work_dir,
    )
    if reuse_session:
        dispatcher.attach_session(
            gui="LLM-Dispatcher",
            name="agent-one",
            provider=dest_provider,
            session_id=seed_ids[dest_provider],
            cwd=str(work_dir),
            apply=True,
        )
        dispatcher.attach_session(
            gui="LLM-Dispatcher",
            name="agent-one",
            provider=source_provider,
            session_id=seed_ids[source_provider],
            cwd=str(work_dir),
            apply=True,
        )
        slot = dispatcher.get_slot_by_id(slot["slot_id"])

    handoff_calls: list[dict] = []
    real_run_handoff = rc.run_post_exit_handoff

    def _recording_handoff(target_python, *, home_dir, payload, stdin_text):
        handoff_calls.append({"target_python": str(target_python), "payload": payload})
        # Execute real handoff in a fresh Python process, simulating an aborted/canceled confirmation
        # in the child when no live provider CLI is installed, OR verify the child reaches preflight.
        return real_run_handoff(target_python, home_dir=home_dir, payload=payload, stdin_text=stdin_text)

    monkeypatch.setattr(rc, "run_post_exit_handoff", _recording_handoff)

    # Simulate stale snapshot vs current on-disk package.
    real_snapshot = rc.capture_runtime_snapshot()
    module_root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("PYTHONPATH", f"{module_root}{os.pathsep}{os.pathsep.join(sys.path)}")
    stale_snapshot = rc.RuntimeSnapshot(
        package_version=real_snapshot.package_version,
        dist_version=real_snapshot.dist_version,
        package_dir=real_snapshot.package_dir,
        package_origin=real_snapshot.package_origin,
        direct_url=real_snapshot.direct_url,
        dist_info_fingerprint=real_snapshot.dist_info_fingerprint,
        source_fingerprint="stale-fingerprint-before-update",
        executable=real_snapshot.executable,
        worker_python_env=real_snapshot.worker_python_env,
        captured_at=real_snapshot.captured_at,
    )
    provider_choice = {"codex": "1", "agy": "2", "claude": "3"}[dest_provider]
    # Decline confirmation ('n\n') inside the fresh child process so it runs entirely in the fresh
    # runtime without spawning a live provider CLI, then exits menu ('1\n').
    stdin_buf = StringIO(f"4\n{provider_choice}\nn\n1\n")
    stdout_buf = StringIO()

    token = _RUNTIME_SNAPSHOT.set(stale_snapshot)
    try:
        rc_code = _run_post_exit_menu(
            dispatcher,
            slot=slot,
            exited_session_identity=(source_provider, slot["current"]["environment_id"], seed_ids[source_provider]),
            provider=source_provider,
            opposite_provider=dest_provider,
            use_color=False,
            show_summary=False,
            input_stream=stdin_buf,
            output_stream=stdout_buf,
            native_args=(),
            cwd_override=None,
            launcher_terminal_context=None,
        )
    finally:
        _RUNTIME_SNAPSHOT.reset(token)

    output = stdout_buf.getvalue()
    assert len(handoff_calls) == 1
    assert handoff_calls[0]["payload"]["choice"] == "4"
    assert "Runtime update detected (source_fingerprint_changed)" in output
    # In the fresh child process, either reused/new prompt ran cleanly or provider CLI unavailability was handled.
    assert rc_code == 0, output
    assert dispatcher.list_pending_launches(gui="LLM-Dispatcher") == []


def test_stale_wrapper_broken_fresh_runtime_refuses_without_reserving_pending_launch_and_recovers(tmp_path, monkeypatch):
    work_dir = tmp_path / "workspace"
    dispatcher, slot = _seed_slot(tmp_path, cwd=work_dir)
    broken_python = tmp_path / "missing_python.exe"

    real_snapshot = rc.capture_runtime_snapshot()
    module_root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("PYTHONPATH", f"{module_root}{os.pathsep}{os.pathsep.join(sys.path)}")
    stale_snapshot = rc.RuntimeSnapshot(
        package_version=real_snapshot.package_version,
        dist_version=real_snapshot.dist_version,
        package_dir=real_snapshot.package_dir,
        package_origin=real_snapshot.package_origin,
        direct_url=real_snapshot.direct_url,
        dist_info_fingerprint=real_snapshot.dist_info_fingerprint,
        source_fingerprint="stale-fingerprint",
        executable=real_snapshot.executable,
        worker_python_env=str(broken_python),
        captured_at=real_snapshot.captured_at,
    )

    monkeypatch.setenv("LLMD_WORKER_PYTHON", str(broken_python))
    # Force target_python to the broken executable even if .exists() is False.
    monkeypatch.setattr(rc, "resolve_target_python", lambda fallback=None: broken_python)

    stdin_buf = StringIO("4\n1\n")
    stdout_buf = StringIO()
    token = _RUNTIME_SNAPSHOT.set(stale_snapshot)
    try:
        rc_code = _run_post_exit_menu(
            dispatcher,
            slot=slot,
            exited_session_identity=("codex", slot["current"]["environment_id"], slot["current"]["native_session_id"]),
            provider="codex",
            opposite_provider="agy",
            use_color=False,
            show_summary=False,
            input_stream=stdin_buf,
            output_stream=stdout_buf,
            native_args=(),
            cwd_override=None,
            launcher_terminal_context=None,
        )
    finally:
        _RUNTIME_SNAPSHOT.reset(token)

    output = stdout_buf.getvalue()
    assert rc_code == 0
    assert "Refused post-exit transition" in output
    assert "No slot state or pending launch was reserved" in output
    assert "llmd doctor" in output
    assert dispatcher.list_pending_launches(gui="LLM-Dispatcher") == []
    refreshed = dispatcher.get_slot_by_id(slot["slot_id"])
    assert refreshed["state"] == "active"
    assert refreshed["current"]["provider"] == "codex"
    assert refreshed["current"]["native_session_id"] == "01a23283-9ab0-7c83-ad39-c70b0540da9f"

    # Recovery: once environment is healthy, a fresh CLI dry-run switch succeeds cleanly.
    monkeypatch.delenv("LLMD_WORKER_PYTHON", raising=False)
    monkeypatch.undo()
    parser = build_parser()
    rec_out = StringIO()
    rec_rc = dispatch(
        parser.parse_args([
            "-H", str(dispatcher.home_dir),
            "switch", "-g", "LLM-Dispatcher", "-n", "agent-one", "-p", "agy", "-d",
        ]),
        parser,
        input_stream=StringIO(),
        output_stream=rec_out,
    )
    assert rec_rc == 0, rec_out.getvalue()


def test_post_exit_handoff_refuses_when_slot_changed_concurrently(tmp_path):
    work_dir = tmp_path / "workspace"
    dispatcher, slot = _seed_slot(tmp_path, cwd=work_dir)
    # Mutate slot to a newer session before handoff executes.
    dispatcher.attach_session(
        gui="LLM-Dispatcher",
        name="agent-one",
        provider="claude",
        session_id="57c40733-d28c-4eeb-b651-602ffdb2b0be",
        cwd=str(work_dir),
        apply=True,
    )
    payload = {
        "choice": "4",
        "slot_id": slot["slot_id"],
        "exited_session_identity": ["codex", slot["current"]["environment_id"], "01a23283-9ab0-7c83-ad39-c70b0540da9f"],
        "provider": "codex",
        "opposite_provider": "agy",
        "use_color": False,
        "show_summary": False,
        "native_args": [],
        "cwd_override": None,
        "launcher_terminal_context": None,
    }
    parser = build_parser()
    out = StringIO()
    rc_code = dispatch(
        parser.parse_args([
            "-H", str(dispatcher.home_dir),
            "post-exit-handoff",
            "--payload-json", json.dumps(payload),
        ]),
        parser,
        input_stream=StringIO(),
        output_stream=out,
    )
    assert rc_code == 2
    assert "Slot state changed before fresh-runtime handoff" in out.getvalue()

    # Also verify state-only change (without session identity change) is rejected.
    dispatcher2, slot2 = _seed_slot(tmp_path / "state_only", cwd=tmp_path / "ws2")
    dispatcher2.set_slot_state(gui="LLM-Dispatcher", name="agent-one", state="completed", apply=True)
    payload2 = {
        **payload,
        "slot_id": slot2["slot_id"],
        "exited_session_identity": [
            slot2["current"]["provider"],
            slot2["current"]["environment_id"],
            slot2["current"]["native_session_id"],
        ],
        "expected_slot_state": "active",
    }
    out2 = StringIO()
    rc_code2 = dispatch(
        parser.parse_args([
            "-H", str(dispatcher2.home_dir),
            "post-exit-handoff",
            "--payload-json", json.dumps(payload2),
        ]),
        parser,
        input_stream=StringIO(),
        output_stream=out2,
    )
    assert rc_code2 == 2
    assert "Slot state changed before fresh-runtime handoff" in out2.getvalue()


@pytest.mark.parametrize(
    "argv",
    [
        ["start", "-g", "LLM-Dispatcher", "-n", "agent-one", "-p", "codex"],
        ["start", "-g", "LLM-Dispatcher", "-n", "agent-one", "-p", "codex", "-N"],
        ["switch", "-g", "LLM-Dispatcher", "-n", "agent-one", "-p", "agy"],
        ["switch", "-g", "LLM-Dispatcher", "-n", "agent-one", "-p", "agy", "-r"],
    ],
)
def test_early_pending_reservation_rejection_across_start_and_switch(tmp_path, monkeypatch, argv):
    from agent_continuity.errors import ContinuityError

    work_dir = tmp_path / "workspace"
    dispatcher, slot = _seed_slot(tmp_path, cwd=work_dir)
    launch = dispatcher.begin_launch(
        gui="LLM-Dispatcher",
        name="agent-one",
        provider="agy",
        cwd=str(work_dir),
        expected_current=(
            slot["current"]["provider"],
            slot["current"]["environment_id"],
            slot["current"]["native_session_id"],
        ),
        check_current=True,
        apply=True,
    )
    launch_id = launch["details"]["launch_id"]

    # Ensure unnecessary discovery, confirmation, or preflight are NOT reached.
    def _forbidden(*_args, **_kwargs):
        raise AssertionError("Discovery/confirmation/preflight should not run when a pending launch exists")

    monkeypatch.setattr("agent_continuity.dispatcher_cli._preflight_new_launch", _forbidden)
    monkeypatch.setattr("agent_continuity.dispatcher_cli._resolve_environment", _forbidden)
    monkeypatch.setattr("agent_continuity.dispatcher_cli._ask_confirmation", _forbidden)

    parser = build_parser()
    with pytest.raises(ContinuityError, match="already pending") as exc_info:
        dispatch(
            parser.parse_args(["-H", str(dispatcher.home_dir), *argv]),
            parser,
            input_stream=StringIO(),
            output_stream=StringIO(),
        )
    assert launch_id in str(exc_info.value)
    assert len(dispatcher.list_pending_launches(gui="LLM-Dispatcher")) == 1
