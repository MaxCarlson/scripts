"""Reliability, failure-injection, transition-parity, recovery, and installed-smoke tests for LLMD."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import zipfile
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_continuity import __version__
from agent_continuity.dispatcher import DispatcherService
from agent_continuity.dispatcher_cli import _doctor_report, _run_pane, build_parser, dispatch
from agent_continuity.errors import ContinuityError, ErrorCode
from agent_continuity.service import ContinuityService


def _seed_slot(
    tmp_path: Path,
    *,
    gui: str = "LLM-Dispatcher",
    name: str = "agent-notifications",
    provider: str = "codex",
    session_id: str = "01a2329d-d9a6-78b2-832d-f27d4525cb49",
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


def test_preflight_blocks_missing_executable_before_reserving_launch(tmp_path, monkeypatch):
    dispatcher, slot = _seed_slot(tmp_path)
    monkeypatch.setattr(
        "agent_continuity.dispatcher_cli._bootstrap_native_argv",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            ContinuityError(ErrorCode.PROVIDER_UNAVAILABLE, "AGY CLI not found on PATH.")
        ),
    )
    parser = build_parser()
    with pytest.raises(ContinuityError, match="AGY CLI not found"):
        dispatch(
            parser.parse_args([
                "-H", str(dispatcher.home_dir),
                "switch", "-g", "LLM-Dispatcher", "-n", "agent-notifications",
                "-p", "agy", "-a",
            ]),
            parser,
            input_stream=StringIO(),
            output_stream=StringIO(),
        )
    assert dispatcher.list_pending_launches(gui="LLM-Dispatcher") == []
    refreshed = dispatcher.get_slot_by_id(slot["slot_id"])
    assert refreshed["current"]["native_session_id"] == "01a2329d-d9a6-78b2-832d-f27d4525cb49"


@pytest.mark.parametrize(
    "stage,exc_factory",
    [
        ("native_bootstrap", lambda: ModuleNotFoundError("No module named 'agent_continuity.native_bootstrap'")),
        ("workflow_prep", lambda: RuntimeError("Workflow bridge crashed unexpectedly")),
        ("bootstrap_argv", lambda: RuntimeError("Unexpected bootstrap argv error")),
        ("terminal_record", lambda: OSError("Terminal record write failed")),
    ],
)
def test_pre_spawn_failure_injection_marks_launch_failed_without_stranding_slot(
    tmp_path, monkeypatch, stage, exc_factory
):
    dispatcher, slot = _seed_slot(tmp_path)
    launch = dispatcher.begin_launch(
        gui="LLM-Dispatcher",
        name="agent-notifications",
        provider="agy",
        cwd=str(tmp_path / "workspace"),
        expected_current=(
            slot["current"]["provider"],
            slot["current"]["environment_id"],
            slot["current"]["native_session_id"],
        ),
        check_current=True,
        apply=True,
    )
    launch_id = launch["details"]["launch_id"]

    if stage == "native_bootstrap":
        monkeypatch.setattr(
            "agent_continuity.dispatcher_cli._native_allocation_qualification",
            lambda _provider: (_ for _ in ()).throw(exc_factory()),
        )
    elif stage == "workflow_prep":
        monkeypatch.setattr(
            dispatcher,
            "prepare_new_session_workflow",
            lambda **kwargs: (_ for _ in ()).throw(exc_factory()),
        )
        dispatcher.workflow_bridge = object()
    elif stage == "bootstrap_argv":
        monkeypatch.setattr(
            "agent_continuity.dispatcher_cli._bootstrap_native_argv",
            lambda *args, **kwargs: (_ for _ in ()).throw(exc_factory()),
        )
    elif stage == "terminal_record":
        monkeypatch.setattr(
            dispatcher,
            "record_terminal_launch",
            lambda *args, **kwargs: (_ for _ in ()).throw(exc_factory()),
        )

    with pytest.raises(ContinuityError):
        _run_pane(
            dispatcher,
            slot_id=slot["slot_id"],
            launch_id=launch_id,
            input_stream=StringIO(),
            output_stream=StringIO(),
            show_summary=False,
        )

    assert dispatcher.list_pending_launches(gui="LLM-Dispatcher") == []
    failed_row = dispatcher._row(
        "SELECT status, failure_detail FROM dispatcher_pending_launches WHERE launch_id = ?",
        (launch_id,),
    )
    assert failed_row is not None
    assert failed_row["status"] == "failed"
    assert failed_row["failure_detail"]

    # Slot is not stranded: existing session can still be resumed cleanly.
    monkeypatch.undo()
    monkeypatch.setattr(
        "agent_continuity.dispatcher_cli._native_argv",
        lambda *args, **kwargs: ["codex", "resume", "01a2329d-d9a6-78b2-832d-f27d4525cb49"],
    )
    monkeypatch.setattr(
        "agent_continuity.dispatcher_cli._run_provider_process",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    rc = _run_pane(
        dispatcher,
        slot_id=slot["slot_id"],
        launch_id=None,
        input_stream=StringIO("1\n"),
        output_stream=StringIO(),
        show_summary=False,
    )
    assert rc == 0


def test_post_spawn_timeout_retains_pending_uncertain_safeguards(tmp_path, monkeypatch):
    dispatcher, slot = _seed_slot(tmp_path)
    launch = dispatcher.begin_launch(
        gui="LLM-Dispatcher",
        name="agent-notifications",
        provider="agy",
        cwd=str(tmp_path / "workspace"),
        expected_current=(
            slot["current"]["provider"],
            slot["current"]["environment_id"],
            slot["current"]["native_session_id"],
        ),
        check_current=True,
        apply=True,
    )
    launch_id = launch["details"]["launch_id"]
    monkeypatch.setattr(
        "agent_continuity.dispatcher_cli._bootstrap_native_argv",
        lambda *args, **kwargs: ["agy", "--print", "init"],
    )
    monkeypatch.setattr(
        "agent_continuity.dispatcher_cli._run_provider_with_progress",
        lambda *args, **kwargs: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd=["agy"], timeout=180)),
    )

    rc = _run_pane(
        dispatcher,
        slot_id=slot["slot_id"],
        launch_id=launch_id,
        input_stream=StringIO(),
        output_stream=StringIO(),
        show_summary=False,
    )
    assert rc == 124
    pending = dispatcher.list_pending_launches(gui="LLM-Dispatcher")
    assert len(pending) == 1
    assert pending[0]["launch_id"] == launch_id
    assert pending[0]["attempt_state"] == "spawn_attempted_uncertain"

    report = _doctor_report(dispatcher, gui="LLM-Dispatcher", agent="agent-notifications")
    dest = report["agents"][0]["pending_destination"]
    assert dest["attempt_state"] == "spawn_attempted_uncertain"
    assert "llmd attach" in dest["recovery_guidance"]

    with pytest.raises(ContinuityError, match="no exact session identity"):
        dispatcher.recover_captured_launch(gui="LLM-Dispatcher", name="agent-notifications", apply=True)


def test_doctor_diagnoses_unattempted_stranded_launch_and_attach_recovers_idempotently(tmp_path):
    dispatcher, slot = _seed_slot(tmp_path)
    launch = dispatcher.begin_launch(
        gui="LLM-Dispatcher",
        name="agent-notifications",
        provider="agy",
        cwd=str(tmp_path / "workspace"),
        expected_current=(
            slot["current"]["provider"],
            slot["current"]["environment_id"],
            slot["current"]["native_session_id"],
        ),
        check_current=True,
        apply=True,
    )
    launch_id = launch["details"]["launch_id"]
    env_id = slot["current"]["environment_id"]

    # Missing spawn evidence must not be equated with inactivity or auto-resolved.
    with pytest.raises(ContinuityError, match="no exact session identity"):
        dispatcher.recover_captured_launch(gui="LLM-Dispatcher", name="agent-notifications", apply=True)

    report = _doctor_report(dispatcher, gui="LLM-Dispatcher", agent="agent-notifications")
    dest = report["agents"][0]["pending_destination"]
    assert dest["attempt_state"] == "pre_spawn_unattempted"
    assert launch_id in dest["recovery_guidance"]

    # Explicit attach with verified replacement session ID resolves the exact pending launch.
    replacement_id = "8202945c-eb2f-4114-b60f-4bafc8f8a4df"
    attached = dispatcher.attach_session(
        gui="LLM-Dispatcher",
        name="agent-notifications",
        provider="agy",
        session_id=replacement_id,
        environment_selector=env_id,
        launch_id=launch_id,
        expected_current=("codex", env_id, "01a2329d-d9a6-78b2-832d-f27d4525cb49"),
        check_current=True,
        apply=True,
    )
    assert attached["applied"] is True
    assert dispatcher.list_pending_launches(gui="LLM-Dispatcher") == []

    # Subsequent recover is idempotent.
    second = dispatcher.recover_captured_launch(gui="LLM-Dispatcher", name="agent-notifications", apply=True)
    assert second["status"] == "already_recovered"


@pytest.mark.parametrize(
    "source_provider,destination_provider",
    [
        ("codex", "agy"),
        ("agy", "codex"),
        ("codex", "claude"),
        ("claude", "codex"),
        ("agy", "claude"),
        ("claude", "agy"),
    ],
)
def test_direct_cli_new_switch_parity_preserves_effective_cwd_across_all_six_pairs(
    tmp_path, monkeypatch, source_provider, destination_provider
):
    from uuid import uuid4

    work_dir = tmp_path / "repo"
    source_id = str(uuid4()) if source_provider == "claude" else f"{source_provider}-src"
    dispatcher, slot = _seed_slot(
        tmp_path,
        provider=source_provider,
        session_id=source_id,
        cwd=str(work_dir),
    )
    reserved_cwds: list[str | None] = []
    orig_begin_launch = DispatcherService.begin_launch

    def capture_begin_launch(self, *args, **kwargs):
        reserved_cwds.append(kwargs.get("cwd"))
        return orig_begin_launch(self, *args, **kwargs)

    monkeypatch.setattr(DispatcherService, "begin_launch", capture_begin_launch)
    monkeypatch.setattr(
        "agent_continuity.dispatcher_cli._bootstrap_native_argv",
        lambda *args, **kwargs: [destination_provider, "bootstrap"],
    )
    monkeypatch.setattr(
        "agent_continuity.dispatcher_cli._native_argv",
        lambda *args, **kwargs: [destination_provider, "interactive"],
    )
    monkeypatch.setattr(
        "agent_continuity.dispatcher_cli._run_provider_with_progress",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=0,
            stdout=(
                '{"type":"thread.started","thread_id":"codex-new"}\n{"type":"turn.completed"}\n'
                if destination_provider == "codex"
                else '{"status":"SUCCESS","conversation_id":"agy-new"}\n'
            ),
            stderr="",
        ),
    )
    monkeypatch.setattr(
        "agent_continuity.dispatcher_cli._run_provider_process",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    if destination_provider == "claude":
        def fake_reconcile_claude(self, *, slot_id, launch_id, environment_id, session_id, **kwargs):
            self.attach_session(
                gui="LLM-Dispatcher",
                name="agent-notifications",
                provider="claude",
                session_id=session_id,
                environment_selector=environment_id,
                launch_id=launch_id,
                apply=True,
                _execution_locks_held=True,
            )
            return {"status": "resolved", "transcript_observed": True}

        monkeypatch.setattr(
            DispatcherService,
            "reconcile_claude_launch_exit",
            fake_reconcile_claude,
        )

    parser = build_parser()
    rc = dispatch(
        parser.parse_args([
            "-H", str(dispatcher.home_dir),
            "switch", "-g", "LLM-Dispatcher", "-n", "agent-notifications",
            "-p", destination_provider, "-a",
        ]),
        parser,
        input_stream=StringIO("1\n"),
        output_stream=StringIO(),
    )
    assert rc == 0
    assert reserved_cwds == [str(work_dir)]


def test_installed_wheel_in_disposable_venv_imports_native_bootstrap_and_runs_cli_smoke(tmp_path):
    module_root = Path(__file__).resolve().parents[1]
    clean_env = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}

    if importlib.util.find_spec("setuptools") is not None:
        wheel_dir = tmp_path / "wheels"
        wheel_dir.mkdir()
        wheel_res = subprocess.run(
            [sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation", "-w", str(wheel_dir), str(module_root)],
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            check=False,
        )
        assert wheel_res.returncode == 0, wheel_res.stdout + wheel_res.stderr
        wheels = list(wheel_dir.glob("agent_continuity-*.whl"))
        assert len(wheels) == 1
        with zipfile.ZipFile(wheels[0]) as zf:
            names = set(zf.namelist())
        assert "agent_continuity/native_bootstrap.py" in names
        assert "agent_continuity/dispatcher_cli.py" in names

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
            [str(venv_py), "-m", "pip", "install", "--no-deps", "--no-index", "--force-reinstall", str(wheels[0])],
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            check=False,
        )
        assert install_res.returncode == 0, install_res.stdout + install_res.stderr
        llmd_cmd = [str(venv_dir / ("Scripts/llmd.exe" if os.name == "nt" else "bin/llmd"))]
        smoke_env = clean_env
    else:
        venv_py = Path(sys.executable)
        smoke_env = {**clean_env, "PYTHONPATH": str(module_root)}
        llmd_cmd = [str(venv_py), "-m", "agent_continuity.dispatcher_cli"]

    import_check = subprocess.run(
        [
            str(venv_py),
            "-c",
            (
                "import sys, agent_continuity, agent_continuity.dispatcher_cli; "
                "assert 'agent_continuity.native_bootstrap' in sys.modules; "
                "assert 'agent_continuity.runtime_discovery' in sys.modules; "
                "assert 'agent_continuity.workspace_ownership' in sys.modules; "
                "print(agent_continuity.__version__)"
            ),
        ],
        cwd=str(tmp_path),
        env=smoke_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert import_check.returncode == 0, import_check.stdout + import_check.stderr
    assert import_check.stdout.strip() == __version__

    ver_res = subprocess.run(
        [*llmd_cmd, "--version"],
        cwd=str(tmp_path),
        env=smoke_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ver_res.returncode == 0, ver_res.stdout + ver_res.stderr
    assert __version__ in ver_res.stdout

    disposable_home = tmp_path / "disposable_llmd_home"
    doc_res = subprocess.run(
        [*llmd_cmd, "-H", str(disposable_home), "doctor", "--json"],
        cwd=str(tmp_path),
        env=smoke_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert doc_res.returncode == 0, doc_res.stdout + doc_res.stderr
    payload = json.loads(doc_res.stdout)
    assert payload["schema_version"] == 1


def test_doctor_reports_claude_reserved_unattempted_without_recommending_recover(tmp_path):
    dispatcher, slot = _seed_slot(tmp_path)
    launch = dispatcher.begin_launch(
        gui="LLM-Dispatcher",
        name="agent-notifications",
        provider="claude",
        cwd=str(tmp_path / "workspace"),
        expected_current=(
            slot["current"]["provider"],
            slot["current"]["environment_id"],
            slot["current"]["native_session_id"],
        ),
        check_current=True,
        apply=True,
    )
    launch_id = launch["details"]["launch_id"]
    dispatcher.reserve_claude_session_id(
        launch_id=launch_id,
        slot_id=slot["slot_id"],
        cwd=str(tmp_path / "workspace"),
    )

    report = _doctor_report(dispatcher, gui="LLM-Dispatcher", agent="agent-notifications")
    dest = report["agents"][0]["pending_destination"]
    assert dest["attempt_state"] == "claude_reserved_unattempted"
    assert "llmd attach" in dest["recovery_guidance"]
    assert "--cancel-unattempted" in dest["recovery_guidance"]


def test_pre_spawn_keyboard_interrupt_marks_launch_failed_while_post_spawn_preserves_pending(
    tmp_path, monkeypatch
):
    dispatcher, slot = _seed_slot(tmp_path)
    launch_pre = dispatcher.begin_launch(
        gui="LLM-Dispatcher",
        name="agent-notifications",
        provider="agy",
        cwd=str(tmp_path / "workspace"),
        expected_current=(
            slot["current"]["provider"],
            slot["current"]["environment_id"],
            slot["current"]["native_session_id"],
        ),
        check_current=True,
        apply=True,
    )
    pre_id = launch_pre["details"]["launch_id"]
    monkeypatch.setattr(
        "agent_continuity.dispatcher_cli._bootstrap_native_argv",
        lambda *args, **kwargs: (_ for _ in ()).throw(KeyboardInterrupt()),
    )
    with pytest.raises(KeyboardInterrupt):
        _run_pane(
            dispatcher,
            slot_id=slot["slot_id"],
            launch_id=pre_id,
            input_stream=StringIO(),
            output_stream=StringIO(),
            show_summary=False,
        )
    assert dispatcher.list_pending_launches(gui="LLM-Dispatcher") == []

    monkeypatch.undo()
    launch_post = dispatcher.begin_launch(
        gui="LLM-Dispatcher",
        name="agent-notifications",
        provider="agy",
        cwd=str(tmp_path / "workspace"),
        expected_current=(
            slot["current"]["provider"],
            slot["current"]["environment_id"],
            slot["current"]["native_session_id"],
        ),
        check_current=True,
        apply=True,
    )
    post_id = launch_post["details"]["launch_id"]
    monkeypatch.setattr(
        "agent_continuity.dispatcher_cli._bootstrap_native_argv",
        lambda *args, **kwargs: ["agy", "--print", "init"],
    )
    monkeypatch.setattr(
        "agent_continuity.dispatcher_cli._run_provider_with_progress",
        lambda *args, **kwargs: (_ for _ in ()).throw(KeyboardInterrupt()),
    )
    with pytest.raises(KeyboardInterrupt):
        _run_pane(
            dispatcher,
            slot_id=slot["slot_id"],
            launch_id=post_id,
            input_stream=StringIO(),
            output_stream=StringIO(),
            show_summary=False,
        )
    pending = dispatcher.list_pending_launches(gui="LLM-Dispatcher")
    assert len(pending) == 1
    assert pending[0]["launch_id"] == post_id
    assert pending[0]["attempt_state"] == "spawn_attempted_uncertain"


def test_start_preflight_blocks_missing_executable_before_reserving_launch(tmp_path, monkeypatch):
    home = tmp_path / "llmd_home"
    work_dir = tmp_path / "workspace"
    work_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(
        "agent_continuity.dispatcher_cli._bootstrap_native_argv",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            ContinuityError(ErrorCode.PROVIDER_UNAVAILABLE, "Codex CLI not found on PATH.")
        ),
    )
    parser = build_parser()
    with pytest.raises(ContinuityError, match="Codex CLI not found"):
        dispatch(
            parser.parse_args([
                "-H", str(home),
                "start", "-g", "LLM-Dispatcher", "-n", "fresh-slot",
                "-p", "codex", "-C", str(work_dir), "-a",
            ]),
            parser,
            input_stream=StringIO(),
            output_stream=StringIO(),
        )
    dispatcher = DispatcherService(ContinuityService(home))
    assert dispatcher.list_pending_launches() == []


def test_r07_bootstrap_attempted_enforced_one_shot_across_restart(tmp_path):
    dispatcher, slot = _seed_slot(tmp_path)
    launch = dispatcher.begin_launch(
        gui="LLM-Dispatcher",
        name="agent-notifications",
        provider="agy",
        cwd=str(tmp_path / "workspace"),
        expected_current=(
            slot["current"]["provider"],
            slot["current"]["environment_id"],
            slot["current"]["native_session_id"],
        ),
        check_current=True,
        apply=True,
    )
    launch_id = launch["details"]["launch_id"]
    dispatcher.record_process_observation(
        slot_id=slot["slot_id"],
        launch_id=launch_id,
        return_code=0,
        outcome="bootstrap_attempt_started",
        detail="Simulated bootstrap start before crash/restart.",
    )
    restarted = DispatcherService(ContinuityService(dispatcher.home_dir))
    with pytest.raises(ContinuityError, match="incomplete bootstrap attempt|already attempted"):
        _run_pane(
            restarted,
            slot_id=slot["slot_id"],
            launch_id=launch_id,
            input_stream=StringIO(),
            output_stream=StringIO(),
            show_summary=False,
        )


def test_r08_pre_spawn_continuity_error_cleans_up_pending_launch(tmp_path, monkeypatch):
    dispatcher, slot = _seed_slot(tmp_path)
    launch = dispatcher.begin_launch(
        gui="LLM-Dispatcher",
        name="agent-notifications",
        provider="agy",
        cwd=str(tmp_path / "workspace"),
        expected_current=(
            slot["current"]["provider"],
            slot["current"]["environment_id"],
            slot["current"]["native_session_id"],
        ),
        check_current=True,
        apply=True,
    )
    launch_id = launch["details"]["launch_id"]
    monkeypatch.setattr(
        "agent_continuity.dispatcher_cli._portable_invocation",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            ContinuityError(ErrorCode.INVALID_INPUT, "Injected pre-spawn ContinuityError")
        ),
    )
    with pytest.raises(ContinuityError, match="Injected pre-spawn ContinuityError"):
        _run_pane(
            dispatcher,
            slot_id=slot["slot_id"],
            launch_id=launch_id,
            input_stream=StringIO(),
            output_stream=StringIO(),
            show_summary=False,
        )
    assert dispatcher.list_pending_launches(gui="LLM-Dispatcher") == []
    row = dispatcher._row(
        "SELECT status, failure_detail FROM dispatcher_pending_launches WHERE launch_id = ?",
        (launch_id,),
    )
    assert row is not None and row["status"] == "failed"


def test_r09_cancel_unattempted_launch_preview_apply_and_refuses_spawned(tmp_path):
    dispatcher, slot = _seed_slot(tmp_path)
    launch = dispatcher.begin_launch(
        gui="LLM-Dispatcher",
        name="agent-notifications",
        provider="agy",
        cwd=str(tmp_path / "workspace"),
        expected_current=(
            slot["current"]["provider"],
            slot["current"]["environment_id"],
            slot["current"]["native_session_id"],
        ),
        check_current=True,
        apply=True,
    )
    launch_id = launch["details"]["launch_id"]
    parser = build_parser()
    out_preview = StringIO()
    rc_preview = dispatch(
        parser.parse_args([
            "-H", str(dispatcher.home_dir),
            "recover", "-g", "LLM-Dispatcher", "--agent-name", "agent-notifications",
            "--launch-id", launch_id, "--cancel-unattempted", "--json",
        ]),
        parser,
        input_stream=StringIO(),
        output_stream=out_preview,
    )
    assert rc_preview == 0
    preview_payload = json.loads(out_preview.getvalue())
    assert preview_payload["applied"] is False
    assert preview_payload["status"] == "preview"
    assert len(dispatcher.list_pending_launches(gui="LLM-Dispatcher")) == 1

    out_apply = StringIO()
    rc_apply = dispatch(
        parser.parse_args([
            "-H", str(dispatcher.home_dir),
            "recover", "-g", "LLM-Dispatcher", "--agent-name", "agent-notifications",
            "--launch-id", launch_id, "--cancel-unattempted", "-a", "--json",
        ]),
        parser,
        input_stream=StringIO(),
        output_stream=out_apply,
    )
    assert rc_apply == 0
    apply_payload = json.loads(out_apply.getvalue())
    assert apply_payload["applied"] is True
    assert apply_payload["status"] == "canceled"
    assert dispatcher.list_pending_launches(gui="LLM-Dispatcher") == []

    # Now create a second launch with bootstrap_attempt_started -> cancel-unattempted must refuse.
    launch2 = dispatcher.begin_launch(
        gui="LLM-Dispatcher",
        name="agent-notifications",
        provider="agy",
        cwd=str(tmp_path / "workspace"),
        expected_current=(
            slot["current"]["provider"],
            slot["current"]["environment_id"],
            slot["current"]["native_session_id"],
        ),
        check_current=True,
        apply=True,
    )
    launch2_id = launch2["details"]["launch_id"]
    dispatcher.record_process_observation(
        slot_id=slot["slot_id"],
        launch_id=launch2_id,
        return_code=0,
        outcome="bootstrap_attempt_started",
        detail="Spawn started",
    )
    with pytest.raises(ContinuityError, match="provider spawn or capture evidence exists"):
        dispatcher.cancel_unattempted_launch(
            gui="LLM-Dispatcher",
            name="agent-notifications",
            launch_id=launch2_id,
            apply=True,
        )


def test_concurrent_cancel_unattempted_blocked_while_launcher_holds_slot_lock(tmp_path, monkeypatch):
    import threading

    dispatcher, slot = _seed_slot(tmp_path)
    launch = dispatcher.begin_launch(
        gui="LLM-Dispatcher",
        name="agent-notifications",
        provider="agy",
        cwd=str(tmp_path / "workspace"),
        expected_current=(
            slot["current"]["provider"],
            slot["current"]["environment_id"],
            slot["current"]["native_session_id"],
        ),
        check_current=True,
        apply=True,
    )
    launch_id = launch["details"]["launch_id"]

    in_pre_spawn_prep = threading.Event()
    cancel_attempted = threading.Event()
    launcher_result: dict[str, object] = {}

    def synchronized_bootstrap_argv(*args, **kwargs):
        in_pre_spawn_prep.set()
        assert cancel_attempted.wait(timeout=10)
        return ["agy", "--print", "init"]

    monkeypatch.setattr("agent_continuity.dispatcher_cli._bootstrap_native_argv", synchronized_bootstrap_argv)
    monkeypatch.setattr("agent_continuity.dispatcher_cli._native_argv", lambda *a, **k: ["agy", "interactive"])
    monkeypatch.setattr(
        "agent_continuity.dispatcher_cli._run_provider_with_progress",
        lambda *a, **k: SimpleNamespace(
            returncode=0,
            stdout='{"status":"SUCCESS","conversation_id":"agy-concurrent"}\n',
            stderr="",
        ),
    )
    monkeypatch.setattr(
        "agent_continuity.dispatcher_cli._run_provider_process",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )

    def run_launcher():
        try:
            launcher_result["rc"] = _run_pane(
                DispatcherService(ContinuityService(dispatcher.home_dir)),
                slot_id=slot["slot_id"],
                launch_id=launch_id,
                input_stream=StringIO("1\n"),
                output_stream=StringIO(),
                show_summary=False,
            )
        except BaseException as exc:
            launcher_result["exc"] = exc

    worker = threading.Thread(target=run_launcher, daemon=True)
    worker.start()
    try:
        assert in_pre_spawn_prep.wait(timeout=10)
        concurrent = DispatcherService(ContinuityService(dispatcher.home_dir))
        with pytest.raises(ContinuityError):
            concurrent.cancel_unattempted_launch(
                gui="LLM-Dispatcher",
                name="agent-notifications",
                launch_id=launch_id,
                apply=True,
            )
    finally:
        cancel_attempted.set()
        worker.join(timeout=10)

    assert "exc" not in launcher_result, repr(launcher_result.get("exc"))
    assert launcher_result.get("rc") == 0
    refreshed = DispatcherService(ContinuityService(dispatcher.home_dir)).get_slot_by_id(slot["slot_id"])
    assert refreshed["current"]["provider"] == "agy"
    assert refreshed["current"]["native_session_id"] == "agy-concurrent"
    assert DispatcherService(ContinuityService(dispatcher.home_dir)).list_pending_launches(gui="LLM-Dispatcher") == []
