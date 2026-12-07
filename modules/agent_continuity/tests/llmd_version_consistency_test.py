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
    """In-process stale-snapshot/monkeypatched handoff wrapper driving real child post-exit-handoff execution."""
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
    expected_generation = rc.extract_runtime_generation(rc.build_runtime_probe_payload())
    payload = {
        "choice": "4",
        "slot_id": slot["slot_id"],
        "exited_session_identity": ["codex", slot["current"]["environment_id"], "01a23283-9ab0-7c83-ad39-c70b0540da9f"],
        "expected_runtime_generation": expected_generation,
        "require_installed_runtime": False,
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


def _write_fake_dist_info(
    site_dir: Path,
    *,
    version: str,
    editable_root: Path | None = None,
    installed_origin_root: Path | None = None,
) -> Path:
    dist_info = site_dir / f"agent_continuity-{version}.dist-info"
    dist_info.mkdir(parents=True, exist_ok=True)
    (dist_info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: agent-continuity\nVersion: {version}\n",
        encoding="utf-8",
    )
    if editable_root is not None:
        (dist_info / "direct_url.json").write_text(
            json.dumps({"url": editable_root.resolve().as_uri(), "dir_info": {"editable": True}}),
            encoding="utf-8",
        )
    if installed_origin_root is not None:
        (dist_info / "RECORD").write_text(
            f"{(installed_origin_root / 'agent_continuity' / '__init__.py').as_posix()},,\n",
            encoding="utf-8",
        )
    return dist_info


def test_source_fingerprint_detects_same_size_preserved_mtime_edit(tmp_path):
    import shutil

    module_root = Path(__file__).resolve().parents[1]
    pkg_copy = tmp_path / "pkg_copy" / "agent_continuity"
    shutil.copytree(module_root / "agent_continuity", pkg_copy)

    fp_initial = rc.compute_package_source_fingerprint(pkg_copy)
    assert fp_initial is not None

    init_file = pkg_copy / "__init__.py"
    orig_bytes = init_file.read_bytes()
    orig_stat = init_file.stat()

    # Touch mtime without changing bytes -> fingerprint must stay identical.
    os.utime(init_file, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns + 5_000_000_000))
    assert rc.compute_package_source_fingerprint(pkg_copy) == fp_initial

    # Same-length edit with restored original mtime -> content identity must detect change.
    edited = orig_bytes.replace(b'__version__ = "', b'__version__ = "')
    if edited == orig_bytes:
        idx = orig_bytes.find(b"2")
        assert idx != -1
        edited = orig_bytes[:idx] + b"9" + orig_bytes[idx + 1 :]
    assert len(edited) == len(orig_bytes)
    init_file.write_bytes(edited)
    os.utime(init_file, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))

    fp_after = rc.compute_package_source_fingerprint(pkg_copy)
    assert fp_after is not None
    assert fp_after != fp_initial


def test_probe_rejects_mismatched_metadata_wrong_origin_multiple_dists_and_source_vs_installed(tmp_path, monkeypatch):
    import shutil

    monkeypatch.chdir(tmp_path)
    module_root = Path(__file__).resolve().parents[1]
    pkg_parent = tmp_path / "pkg_src"
    shutil.copytree(module_root / "agent_continuity", pkg_parent / "agent_continuity")

    # 1. Legitimate source-only execution (no dist-info): ok=True, runtime_qualification="source_only",
    #    accepted when require_installed=False, rejected when require_installed=True.
    monkeypatch.setenv("PYTHONPATH", str(pkg_parent))
    source_only_probe = rc.probe_fresh_runtime(Path(sys.executable), require_installed=False)
    assert source_only_probe.ok is True, source_only_probe.diagnostic
    assert source_only_probe.payload is not None
    assert source_only_probe.payload["install_mode"] == "uninstalled_or_source"
    assert source_only_probe.payload["runtime_qualification"] == "source_only"
    assert source_only_probe.payload["installed_runtime_qualified"] is False

    require_installed_probe = rc.probe_fresh_runtime(Path(sys.executable), require_installed=True)
    assert require_installed_probe.ok is False
    assert "installed_runtime_required" in (require_installed_probe.diagnostic or "")

    # 2. Mismatched dist metadata (2.7.0 dist-info vs 2.8.2 package) -> rejected!
    site_mismatch = tmp_path / "site_mismatch"
    _write_fake_dist_info(site_mismatch, version="2.7.0", editable_root=pkg_parent)
    monkeypatch.setenv("PYTHONPATH", f"{pkg_parent}{os.pathsep}{site_mismatch}")
    mismatch_probe = rc.probe_fresh_runtime(Path(sys.executable))
    assert mismatch_probe.ok is False
    assert mismatch_probe.payload is not None
    assert mismatch_probe.payload["version_mismatch"] is True
    assert "version_mismatch" in mismatch_probe.payload["provenance_issues"]
    assert mismatch_probe.payload["runtime_qualification"] == "inconsistent"

    # 3. Wrong editable origin (dist-info points to a different directory) -> rejected!
    site_wrong_origin = tmp_path / "site_wrong_origin"
    wrong_root = tmp_path / "other_checkout"
    wrong_root.mkdir()
    _write_fake_dist_info(site_wrong_origin, version=__version__, editable_root=wrong_root)
    monkeypatch.setenv("PYTHONPATH", f"{pkg_parent}{os.pathsep}{site_wrong_origin}")
    origin_probe = rc.probe_fresh_runtime(Path(sys.executable))
    assert origin_probe.ok is False
    assert origin_probe.payload is not None
    assert "editable_origin_mismatch" in origin_probe.payload["provenance_issues"]

    # 4. Wrong non-editable installed origin (RECORD points elsewhere) -> rejected!
    site_wrong_installed = tmp_path / "site_wrong_installed"
    other_site_pkg = tmp_path / "other_site_pkg"
    (other_site_pkg / "agent_continuity").mkdir(parents=True)
    (other_site_pkg / "agent_continuity" / "__init__.py").write_text(f'__version__ = "{__version__}"\n', encoding="utf-8")
    _write_fake_dist_info(site_wrong_installed, version=__version__, installed_origin_root=other_site_pkg)
    monkeypatch.setenv("PYTHONPATH", f"{pkg_parent}{os.pathsep}{site_wrong_installed}")
    installed_origin_probe = rc.probe_fresh_runtime(Path(sys.executable))
    assert installed_origin_probe.ok is False
    assert installed_origin_probe.payload is not None
    assert "installed_origin_mismatch" in installed_origin_probe.payload["provenance_issues"]

    # 5. Multiple distributions on sys.path -> rejected!
    site_dup_a = tmp_path / "site_dup_a"
    site_dup_b = tmp_path / "site_dup_b"
    _write_fake_dist_info(site_dup_a, version=__version__, editable_root=pkg_parent)
    _write_fake_dist_info(site_dup_b, version="2.7.0", editable_root=pkg_parent)
    monkeypatch.setenv("PYTHONPATH", f"{pkg_parent}{os.pathsep}{site_dup_a}{os.pathsep}{site_dup_b}")
    dup_probe = rc.probe_fresh_runtime(Path(sys.executable))
    assert dup_probe.ok is False
    assert dup_probe.payload is not None
    assert "multiple_distributions" in dup_probe.payload["provenance_issues"]


def test_invalid_llmd_worker_python_fails_closed_without_silent_fallback(tmp_path, monkeypatch):
    work_dir = tmp_path / "workspace"
    dispatcher, slot = _seed_slot(tmp_path, cwd=work_dir)
    snapshot = rc.capture_runtime_snapshot()

    missing_python = tmp_path / "nonexistent_python.exe"
    monkeypatch.setenv("LLMD_WORKER_PYTHON", str(missing_python))

    resolved = rc.resolve_target_python(Path(sys.executable))
    assert resolved == missing_python.resolve(strict=False)
    drift = rc.detect_runtime_drift(snapshot)
    assert drift.drifted is True
    assert "invalid_worker_python_override" in drift.reasons

    stdin_buf = StringIO("4\n1\n")
    stdout_buf = StringIO()
    token = _RUNTIME_SNAPSHOT.set(snapshot)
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
    assert dispatcher.list_pending_launches(gui="LLM-Dispatcher") == []

    # Directory path override must also fail closed without falling back.
    dir_override = tmp_path / "some_dir"
    dir_override.mkdir()
    monkeypatch.setenv("LLMD_WORKER_PYTHON", str(dir_override))
    assert rc.resolve_target_python(Path(sys.executable)) == dir_override.resolve(strict=False)
    probe = rc.probe_fresh_runtime(rc.resolve_target_python(Path(sys.executable)))
    assert probe.ok is False


def test_cross_process_probe_to_handoff_generation_change_refuses_before_slot_mutation(tmp_path, monkeypatch):
    import shutil

    module_root = Path(__file__).resolve().parents[1]
    pkg_parent = tmp_path / "pkg_src"
    shutil.copytree(module_root / "agent_continuity", pkg_parent / "agent_continuity")

    work_dir = tmp_path / "workspace"
    dispatcher, slot = _seed_slot(tmp_path, cwd=work_dir)
    monkeypatch.chdir(work_dir)
    monkeypatch.setenv("PYTHONPATH", str(pkg_parent))

    # Capture stale snapshot, then run _maybe_handoff_stale_runtime so probe runs against pkg_src,
    # and mutate pkg_src/__init__.py between probe_fresh_runtime and run_post_exit_handoff.
    real_snapshot = rc.capture_runtime_snapshot()
    stale_snapshot = rc.RuntimeSnapshot(
        package_version=real_snapshot.package_version,
        dist_version=real_snapshot.dist_version,
        package_dir=pkg_parent / "agent_continuity",
        package_origin=pkg_parent / "agent_continuity" / "__init__.py",
        direct_url=real_snapshot.direct_url,
        dist_info_fingerprint=real_snapshot.dist_info_fingerprint,
        source_fingerprint="stale-fingerprint-before-update",
        executable=real_snapshot.executable,
        worker_python_env=real_snapshot.worker_python_env,
        captured_at=real_snapshot.captured_at,
    )

    real_run_handoff = rc.run_post_exit_handoff

    def _mutate_between_probe_and_handoff(target_python, *, home_dir, payload, stdin_text):
        init_file = pkg_parent / "agent_continuity" / "__init__.py"
        init_file.write_text(init_file.read_text(encoding="utf-8") + "\n# toctou race\n", encoding="utf-8")
        return real_run_handoff(target_python, home_dir=home_dir, payload=payload, stdin_text=stdin_text)

    monkeypatch.setattr(rc, "run_post_exit_handoff", _mutate_between_probe_and_handoff)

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
            input_stream=StringIO("4\n3\nn\n1\n"),
            output_stream=stdout_buf,
            native_args=(),
            cwd_override=None,
            launcher_terminal_context=None,
        )
    finally:
        _RUNTIME_SNAPSHOT.reset(token)

    output = stdout_buf.getvalue()
    assert rc_code == 2, output
    assert "Runtime generation changed between probe and handoff execution" in output
    assert "source_fingerprint" in output
    assert dispatcher.list_pending_launches(gui="LLM-Dispatcher") == []
    refreshed = dispatcher.get_slot_by_id(slot["slot_id"])
    assert refreshed["state"] == "active"


def test_startup_inconsistent_installation_refuses_post_exit_transition_without_drift_while_preserving_source_only(
    tmp_path, monkeypatch
):
    import shutil

    from agent_continuity.dispatcher_cli import _maybe_handoff_stale_runtime

    work_dir = tmp_path / "workspace"
    dispatcher, slot = _seed_slot(tmp_path, cwd=work_dir)
    monkeypatch.chdir(work_dir)

    # 1. Legitimate source-only execution (no dist-info): must proceed in-process without handoff.
    source_snapshot = rc.capture_runtime_snapshot()
    if source_snapshot.dist_version is None:
        source_drift = rc.detect_runtime_drift(source_snapshot)
        assert source_drift.drifted is False
        assert source_drift.reasons == ()

        def _unexpected_probe(*_args, **_kwargs):
            raise AssertionError("Healthy source-only runtime should not trigger fresh-runtime probe")

        monkeypatch.setattr(rc, "probe_fresh_runtime", _unexpected_probe)
        token = _RUNTIME_SNAPSHOT.set(source_snapshot)
        try:
            status, handoff_rc = _maybe_handoff_stale_runtime(
                dispatcher,
                choice="4",
                slot=slot,
                exited_session_identity=("codex", slot["current"]["environment_id"], slot["current"]["native_session_id"]),
                provider="codex",
                opposite_provider="agy",
                use_color=False,
                show_summary=False,
                input_stream=StringIO("2\nn\n"),
                output_stream=StringIO(),
                native_args=(),
                cwd_override=None,
                launcher_terminal_context=None,
            )
        finally:
            _RUNTIME_SNAPSHOT.reset(token)
        assert (status, handoff_rc) == ("proceed", None)
        monkeypatch.undo()
        monkeypatch.chdir(work_dir)

    # 2. Installation already inconsistent at wrapper startup (e.g., 2.7.0 dist-info vs 2.8.2 source)
    #    with zero on-disk changes during the session: must NOT return "proceed", must fail closed.
    module_root = Path(__file__).resolve().parents[1]
    pkg_parent = tmp_path / "pkg_src"
    shutil.copytree(module_root / "agent_continuity", pkg_parent / "agent_continuity")
    site_mismatch = tmp_path / "site_mismatch"
    _write_fake_dist_info(site_mismatch, version="2.7.0", editable_root=pkg_parent)

    monkeypatch.syspath_prepend(str(site_mismatch))
    monkeypatch.setenv("PYTHONPATH", f"{module_root}{os.pathsep}{site_mismatch}")
    inconsistent_snapshot = rc.capture_runtime_snapshot()
    assert inconsistent_snapshot.dist_version == "2.7.0"
    assert inconsistent_snapshot.package_version == __version__

    drift = rc.detect_runtime_drift(inconsistent_snapshot)
    assert drift.drifted is True
    assert "version_mismatch" in drift.reasons

    stdout_buf = StringIO()
    token = _RUNTIME_SNAPSHOT.set(inconsistent_snapshot)
    try:
        rc_code = _run_post_exit_menu(
            dispatcher,
            slot=slot,
            exited_session_identity=("codex", slot["current"]["environment_id"], slot["current"]["native_session_id"]),
            provider="codex",
            opposite_provider="agy",
            use_color=False,
            show_summary=False,
            input_stream=StringIO("4\n1\n"),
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
    assert dispatcher.list_pending_launches(gui="LLM-Dispatcher") == []
    assert dispatcher.get_slot_by_id(slot["slot_id"])["state"] == "active"


def test_missing_or_unreadable_fingerprints_fail_closed_across_probe_and_generation_verification(
    tmp_path, monkeypatch
):
    # 1. Empty .dist-info directory must return None (no mtime fallback).
    empty_dist_info = tmp_path / "agent_continuity-2.8.2.dist-info"
    empty_dist_info.mkdir()

    class _FakeDist:
        _path = empty_dist_info

    assert rc._compute_dist_info_fingerprint(_FakeDist()) is None

    # 2. verify_runtime_generation must reject missing/empty source or installed dist fingerprints
    #    even when expected and actual match as None/"".
    base_source_only = {
        "package_version": __version__,
        "dist_version": None,
        "install_mode": "uninstalled_or_source",
        "package_origin": str(Path(rc.__file__).resolve()),
        "dist_info_fingerprint": None,
        "source_fingerprint": "abc123",
        "executable": str(Path(sys.executable).resolve()),
    }
    assert rc.verify_runtime_generation(base_source_only, dict(base_source_only)) == (True, ())

    missing_source_gen = {**base_source_only, "source_fingerprint": None}
    ok_src, mismatches_src = rc.verify_runtime_generation(missing_source_gen, dict(missing_source_gen))
    assert ok_src is False
    assert "source_fingerprint_unavailable" in mismatches_src

    missing_dist_fp_gen = {
        **base_source_only,
        "dist_version": __version__,
        "install_mode": "editable",
        "dist_info_fingerprint": None,
    }
    ok_dist, mismatches_dist = rc.verify_runtime_generation(missing_dist_fp_gen, dict(missing_dist_fp_gen))
    assert ok_dist is False
    assert "dist_info_fingerprint_unavailable" in mismatches_dist

    # 3. build_runtime_probe_payload must mark unavailable fingerprints as inconsistent (ok=False).
    monkeypatch.setattr(rc, "compute_package_source_fingerprint", lambda _pkg_dir: None)
    probe_no_src = rc.build_runtime_probe_payload()
    assert probe_no_src["ok"] is False
    assert "source_fingerprint_unavailable" in probe_no_src["provenance_issues"]
    assert probe_no_src["runtime_qualification"] == "inconsistent"
    monkeypatch.undo()

    monkeypatch.setattr(
        rc,
        "_inspect_distribution_state",
        lambda package_origin=None: (__version__, {"url": "file:///x", "dir_info": {"editable": True}}, None, []),
    )
    probe_no_dist_fp = rc.build_runtime_probe_payload()
    assert probe_no_dist_fp["ok"] is False
    assert probe_no_dist_fp["installed_runtime_qualified"] is False
    assert "dist_info_fingerprint_unavailable" in probe_no_dist_fp["provenance_issues"]
    monkeypatch.undo()

    # 4. probe_fresh_runtime must fail closed if a child payload omits required fingerprints even with ok=True.
    fake_payload = json.dumps({**base_source_only, "ok": True, "source_fingerprint": None, "provenance_issues": []})
    monkeypatch.setattr(
        rc.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(args=[], returncode=0, stdout=fake_payload, stderr=""),
    )
    probe_res = rc.probe_fresh_runtime(Path(sys.executable))
    assert probe_res.ok is False
    assert "source_fingerprint_unavailable" in (probe_res.diagnostic or "")
    monkeypatch.undo()

    # 5. post-exit-handoff must reject expected_runtime_generation with unavailable source_fingerprint.
    work_dir = tmp_path / "workspace"
    dispatcher, slot = _seed_slot(tmp_path, cwd=work_dir)
    handoff_payload = {
        "choice": "4",
        "slot_id": slot["slot_id"],
        "exited_session_identity": [
            slot["current"]["provider"],
            slot["current"]["environment_id"],
            slot["current"]["native_session_id"],
        ],
        "expected_slot_state": slot["state"],
        "expected_runtime_generation": missing_source_gen,
        "require_installed_runtime": False,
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
        parser.parse_args(["-H", str(dispatcher.home_dir), "post-exit-handoff", "--payload-json", json.dumps(handoff_payload)]),
        parser,
        input_stream=StringIO(),
        output_stream=out,
    )
    assert rc_code == 2
    assert "source_fingerprint_unavailable" in out.getvalue()
    assert dispatcher.list_pending_launches(gui="LLM-Dispatcher") == []
    refreshed = dispatcher.get_slot_by_id(slot["slot_id"])
    assert refreshed["state"] == "active"
    assert refreshed["current"]["provider"] == "codex"
