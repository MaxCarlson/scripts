"""Regression tests for LLMD-66 cross-provider switching, destination-policy authorization, and detachment safeguards."""

from __future__ import annotations

import json
import subprocess
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from agent_continuity import dispatcher_cli
from agent_continuity.dispatcher import DispatcherService
from agent_continuity.dispatcher_cli import build_parser, dispatch
from agent_continuity.errors import ContinuityError
from agent_continuity.launch_context import VERIFIED_CAPABILITIES, resolve_portable_launch_context
from agent_continuity.runtime_discovery import (
    AttachmentState,
    EvidenceAvailability,
    EvidenceConfidence,
    MatchStatus,
    ProcessLiveness,
    SessionIdentityState,
)


def _init_git_repo(path: Path, branch: str = "main") -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", branch, str(path)], check=True, capture_output=True, text=True)
    for key, value in (("user.name", "LLMD Test"), ("user.email", "llmd-test@example.invalid")):
        subprocess.run(["git", "-C", str(path), "config", key, value], check=True, capture_output=True, text=True)
    (path / "tracked.txt").write_text("seed\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "tracked.txt"], check=True, capture_output=True, text=True)
    subprocess.run(["git", "-C", str(path), "commit", "-m", "seed"], check=True, capture_output=True, text=True)


def _seed_slot_with_launch(
    tmp_path: Path,
    *,
    gui: str = "Knowledge-Memory",
    agent: str = "memory-core",
    provider: str = "codex",
    session_id: str = "01a23221-e764-7022-984c-221e2ede9d51",
    settings: dict | None = None,
    cwd: Path | None = None,
    workflow_type: str | None = "handoff",
) -> tuple[DispatcherService, dict, Path]:
    home = tmp_path / "registry"
    worktree = cwd or (tmp_path / "worktree")
    _init_git_repo(worktree)
    dispatcher = DispatcherService(home_dir=home)
    dispatcher.create_gui(gui, apply=True)
    dispatcher.create_slot(gui=gui, name=agent, apply=True)
    if workflow_type is not None:
        dispatcher.set_workflow_type(gui=gui, agent=agent, workflow_type=workflow_type, apply=True)
    dispatcher.attach_session(
        gui=gui, name=agent, provider=provider, session_id=session_id,
        cwd=str(worktree), apply=True,
    )
    slot = dispatcher.get_slot(gui=gui, name=agent)
    env_id = slot["current"]["environment_id"]
    dispatcher.record_terminal_launch({
        "launch_id": f"tlaunch_{uuid4().hex[:12]}",
        "terminal_session_id": str(uuid4()),
        "gui_id": slot["gui_id"],
        "gui_alias": gui,
        "slot_id": slot["slot_id"],
        "slot_name": agent,
        "provider": provider,
        "native_session_id": session_id,
        "environment_id": env_id,
        "launch_started_at": "2026-12-06T12:00:00Z",
        "launch_exited_at": "2026-12-06T12:05:00Z",
        "status": "exited",
        "exit_code": 0,
        "requested_cwd": str(worktree),
        "effective_cwd": str(worktree),
        "native_cwd": str(worktree),
        "git_repository": str(worktree),
        "git_worktree": str(worktree),
        "git_branch": "main",
        "settings": dict(settings or {}),
    })
    return dispatcher, dispatcher.get_slot(gui=gui, name=agent), worktree


def test_incident_codex_to_agy_direct_switch_preview_refusal_and_authorized_execution(tmp_path: Path, monkeypatch) -> None:
    """Reproduce LLMD-INC-20261206-01: preview succeeds, un-authorized apply refuses, -D succeeds."""
    dispatcher, slot, worktree = _seed_slot_with_launch(
        tmp_path,
        settings={
            "sandbox": "workspace-write",
            "approval_policy": "on-request",
            "reasoning_effort": "high",
            "search": True,
            "model": "gpt-5.2-codex",
        },
    )
    invoked: list[list[str]] = []

    def fake_run(argv, **kwargs):
        invoked.append(list(argv))
        if "--print" in argv:
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"conversation_id": "agy-new-session", "status": "SUCCESS", "response": "READY"}),
                stderr="",
            )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(dispatcher_cli, "_native_argv",
                        lambda _d, provider, session_id, **_kw: [f"fake-{provider}", session_id or "<new>", *(_kw.get("native_args") or ())])
    monkeypatch.setattr(dispatcher_cli, "_bootstrap_native_argv",
                        lambda _d, provider, **_kw: [f"fake-{provider}-bootstrap", "--print", "READY"])
    monkeypatch.setattr(dispatcher_cli, "_run_provider_process", fake_run)
    monkeypatch.setattr(dispatcher_cli, "detect_runtime_kind", lambda: "windows")

    parser = build_parser()

    # 1. Dry-run JSON preview must succeed and report material conflicts + translated settings.
    preview_out = StringIO()
    rc = dispatch(parser.parse_args([
        "-H", str(dispatcher.home_dir), "-j", "switch",
        "-g", "Knowledge-Memory", "-n", "memory-core", "-p", "agy", "-C", str(worktree), "-d",
    ]), parser, input_stream=StringIO(), output_stream=preview_out)
    assert rc == 0
    payload = json.loads(preview_out.getvalue())
    assert payload["applied"] is False
    preview = payload["launch_preview"]
    policy = preview["destination_policy"]
    assert policy["authorization_required"] is True
    assert policy["authorized"] is False
    assert {item["key"] for item in policy["material_conflicts"]} == {"filesystem", "approval"}
    assert any(item["key"] == "search" for item in policy["discarded_non_material"])
    assert "--effort" in preview["interactive_resume_argv_template"]
    assert "high" in preview["interactive_resume_argv_template"]
    assert "--sandbox" not in preview["interactive_resume_argv_template"]
    assert "--ask-for-approval" not in preview["interactive_resume_argv_template"]
    assert "--search" not in preview["interactive_resume_argv_template"]
    assert invoked == []

    # 2. Execution without -D must refuse cleanly without reserving a launch.
    with pytest.raises(ContinuityError, match="accept-destination-defaults"):
        dispatch(parser.parse_args([
            "-H", str(dispatcher.home_dir), "switch",
            "-g", "Knowledge-Memory", "-n", "memory-core", "-p", "agy", "-C", str(worktree), "-a",
        ]), parser, input_stream=StringIO(), output_stream=StringIO())
    assert dispatcher.list_pending_launches() == []
    assert dispatcher.get_slot(gui="Knowledge-Memory", name="memory-core")["current"]["provider"] == "codex"
    assert invoked == []

    # 3. Execution with -D must translate compatible settings, discard incompatible ones, and succeed.
    exec_rc = dispatch(parser.parse_args([
        "-H", str(dispatcher.home_dir), "switch",
        "-g", "Knowledge-Memory", "-n", "memory-core", "-p", "agy", "-C", str(worktree), "-D", "-a",
    ]), parser, input_stream=StringIO(), output_stream=StringIO())
    assert exec_rc == 0
    assert len(invoked) == 2
    resume_argv = invoked[1]
    assert resume_argv == ["fake-agy", "agy-new-session", "--effort", "high"]
    updated = dispatcher.get_slot(gui="Knowledge-Memory", name="memory-core")
    assert updated["current"]["provider"] == "agy"
    assert updated["current"]["native_session_id"] == "agy-new-session"
    assert updated["workflow_type"] == "handoff"
    saved_ctx = dispatcher.get_portable_launch_context(
        slot_id=slot["slot_id"], provider="agy",
        environment_id=updated["current"]["environment_id"], session_id="agy-new-session",
    )
    assert "filesystem" not in saved_ctx["semantic_settings"]
    assert "approval" not in saved_ctx["semantic_settings"]
    assert saved_ctx["semantic_settings"]["reasoning_effort"] == "high"
    assert saved_ctx["destination_preferences"]["codex"]["model"] == "gpt-5.2-codex"
    assert saved_ctx["destination_policy"]["accepted_destination_defaults"] is True
    assert set(saved_ctx["destination_policy"]["discarded_material_settings"]) == {"filesystem", "approval"}


def test_incident_interactive_exit_menu_option_four_accepts_destination_defaults_and_cancels_safely(
    tmp_path: Path, monkeypatch,
) -> None:
    """Reproduce interactive continue -> exit -> option 4 -> AGY -> authorize new + destination defaults."""
    dispatcher, slot, worktree = _seed_slot_with_launch(
        tmp_path,
        settings={"sandbox": "workspace-write", "approval_policy": "on-request", "reasoning_effort": "high"},
    )
    invoked: list[list[str]] = []

    def fake_run(argv, **kwargs):
        invoked.append(list(argv))
        if "--print" in argv:
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"conversation_id": "agy-interactive-session", "status": "SUCCESS", "response": "READY"}),
                stderr="",
            )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(dispatcher_cli, "_native_argv",
                        lambda _d, provider, session_id, **_kw: [f"fake-{provider}", session_id or "<new>", *(_kw.get("native_args") or ())])
    monkeypatch.setattr(dispatcher_cli, "_bootstrap_native_argv",
                        lambda _d, provider, **_kw: [f"fake-{provider}-bootstrap", "--print", "READY"])
    monkeypatch.setattr(dispatcher_cli, "_run_provider_process", fake_run)
    monkeypatch.setattr(dispatcher_cli, "detect_runtime_kind", lambda: "windows")
    monkeypatch.setattr(
        DispatcherService, "observe_runtime_session",
        lambda _self, _p, _e, _s: SimpleNamespace(
            process_liveness=ProcessLiveness.EXITED,
            known_process_liveness=ProcessLiveness.EXITED,
            process_availability=EvidenceAvailability.COMPLETE,
            identity_conflict=False,
            evidence_conflict=False,
        ),
    )

    parser = build_parser()

    # 1. Cancel at destination-defaults prompt -> must return safely to exit menu and preserve Codex session.
    cancel_out = StringIO()
    cancel_rc = dispatch(parser.parse_args([
        "-H", str(dispatcher.home_dir), "continue",
        "-g", "Knowledge-Memory", "-n", "memory-core", "--",
        "--sandbox", "workspace-write", "--ask-for-approval", "on-request",
        "--config", "model_reasoning_effort=high", "--search",
    ]), parser, input_stream=StringIO("4\n2\ny\nn\n1\n"), output_stream=cancel_out)
    assert cancel_rc == 0
    assert cancel_out.getvalue().count("[4] Switch provider") == 2
    assert "Authorization scope:" in cancel_out.getvalue()
    assert "provider argv" not in cancel_out.getvalue()
    assert dispatcher.get_slot(gui="Knowledge-Memory", name="memory-core")["current"]["provider"] == "codex"
    assert dispatcher.list_pending_launches() == []
    assert len(invoked) == 1

    # 2. Authorize new conversation ('y') and destination defaults ('y') -> must switch to AGY with translated effort.
    invoked.clear()
    ok_out = StringIO()
    ok_rc = dispatch(parser.parse_args([
        "-H", str(dispatcher.home_dir), "continue",
        "-g", "Knowledge-Memory", "-n", "memory-core", "-C", str(worktree), "--",
        "--sandbox", "workspace-write", "--ask-for-approval", "on-request",
        "--config", "model_reasoning_effort=high", "--search",
    ]), parser, input_stream=StringIO("4\n2\ny\ny\n1\n"), output_stream=ok_out)
    assert ok_rc == 0
    assert "Discarding incompatible non-material CODEX options for AGY: search" in ok_out.getvalue()
    assert f"preserving compatible -C {worktree}" in ok_out.getvalue()
    assert len(invoked) == 3  # codex continue, agy bootstrap, agy resume
    assert invoked[2] == ["fake-agy", "agy-interactive-session", "--effort", "high"]
    assert dispatcher.get_slot(gui="Knowledge-Memory", name="memory-core")["current"]["native_session_id"] == "agy-interactive-session"


@pytest.mark.parametrize(
    "source_provider,destination_provider,source_settings,expected_material_keys,expected_flag",
    [
        ("codex", "agy", {"sandbox": "workspace-write", "approval_policy": "on-request", "reasoning_effort": "high", "search": True}, {"filesystem", "approval"}, "--effort"),
        ("codex", "claude", {"sandbox": "read-only", "approval_policy": "never", "reasoning_effort": "medium"}, {"filesystem", "approval"}, "--effort"),
        ("agy", "codex", {"sandbox": True, "reasoning_effort": "high"}, {"agy_terminal_sandbox"}, "model_reasoning_effort=high"),
        ("agy", "claude", {"sandbox": True, "reasoning_effort": "low"}, {"agy_terminal_sandbox"}, "--effort"),
        ("claude", "codex", {"permission_mode": "plan", "reasoning_effort": "high"}, {"permission_mode"}, "model_reasoning_effort=high"),
        ("claude", "agy", {"permission_mode": "acceptEdits", "reasoning_effort": "medium"}, {"permission_mode"}, "--effort"),
    ],
)
def test_all_six_directed_provider_pairs_require_authorization_and_translate_cleanly(
    tmp_path: Path, monkeypatch, source_provider, destination_provider,
    source_settings, expected_material_keys, expected_flag,
) -> None:
    """Verify all six directed provider pairs: refusal without -D, preview, and exact argv with -D."""
    extra_dir = tmp_path / "extra-dir"
    extra_dir.mkdir()
    settings = {**source_settings, "additional_directories": [str(extra_dir)], "model": f"{source_provider}-model"}
    source_session = str(uuid4()) if source_provider == "claude" else f"{source_provider}-src"
    dispatcher, slot, worktree = _seed_slot_with_launch(
        tmp_path, provider=source_provider, session_id=source_session, settings=settings,
        workflow_type=None,
    )
    invoked: list[list[str]] = []

    def fake_run(argv, **kwargs):
        invoked.append(list(argv))
        if "--print" in argv:
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({
                    "conversation_id": f"{destination_provider}-dst",
                    "thread_id": f"{destination_provider}-dst",
                    "type": "thread.started",
                    "status": "SUCCESS",
                    "response": "READY",
                }),
                stderr="",
            )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(dispatcher_cli, "_native_argv",
                        lambda _d, provider, session_id, **_kw: [f"fake-{provider}", session_id or "<new>", *(_kw.get("native_args") or ())])
    monkeypatch.setattr(dispatcher_cli, "_bootstrap_native_argv",
                        lambda _d, provider, **_kw: [f"fake-{provider}-bootstrap", "--print", "READY"])
    monkeypatch.setattr(dispatcher_cli, "_extract_bootstrap_session_id",
                        lambda provider, _stdout: f"{provider}-dst")
    monkeypatch.setattr(dispatcher_cli, "_run_provider_process", fake_run)
    monkeypatch.setattr(dispatcher_cli, "detect_runtime_kind", lambda: "windows")
    if destination_provider == "claude":
        from agent_continuity.providers.claude import ClaudeAdapter

        monkeypatch.setattr(
            ClaudeAdapter, "get_session_metadata",
            lambda _self, session_id: {
                "provider": "claude",
                "native_session_id": session_id,
                "transcript_reference": "fake-transcript.jsonl",
                "metadata_source": "test_fixture",
            },
        )

    parser = build_parser()
    # Dry-run preview works without -D.
    out = StringIO()
    assert dispatch(parser.parse_args([
        "-H", str(dispatcher.home_dir), "-j", "switch",
        "-g", "Knowledge-Memory", "-n", "memory-core", "-p", destination_provider, "-d",
    ]), parser, input_stream=StringIO(), output_stream=out) == 0
    preview = json.loads(out.getvalue())["launch_preview"]
    assert preview["destination_policy"]["authorization_required"] is True
    assert {item["key"] for item in preview["destination_policy"]["material_conflicts"]} == expected_material_keys

    # Apply without -D refuses.
    with pytest.raises(ContinuityError):
        dispatch(parser.parse_args([
            "-H", str(dispatcher.home_dir), "switch",
            "-g", "Knowledge-Memory", "-n", "memory-core", "-p", destination_provider, "-a",
        ]), parser, input_stream=StringIO(), output_stream=StringIO())
    assert invoked == []

    # Apply with -D succeeds and preserves compatible settings + extra_dir without source model.
    assert dispatch(parser.parse_args([
        "-H", str(dispatcher.home_dir), "switch",
        "-g", "Knowledge-Memory", "-n", "memory-core", "-p", destination_provider, "-D", "-a",
    ]), parser, input_stream=StringIO(), output_stream=StringIO()) == 0
    final_argv = invoked[-1]
    assert any(expected_flag in token for token in final_argv)
    assert "--add-dir" in final_argv and str(extra_dir) in final_argv
    assert f"{source_provider}-model" not in final_argv


def test_agy_boolean_sandbox_never_equated_with_codex_filesystem(tmp_path: Path) -> None:
    """Verify resolve_portable_launch_context keeps AGY boolean sandbox distinct from Codex filesystem."""
    _, preview = resolve_portable_launch_context(
        {"provider": "codex", "semantic_settings": {"filesystem": "workspace-write"}},
        "agy",
        capabilities=VERIFIED_CAPABILITIES,
    )
    item = next(entry for entry in preview if entry.key == "filesystem")
    assert item.status == "unsupported"
    assert "boolean" in (item.reason or "").casefold()

    _, agy_to_codex = resolve_portable_launch_context(
        {"provider": "agy", "semantic_settings": {"agy_terminal_sandbox": True}},
        "codex",
        capabilities=VERIFIED_CAPABILITIES,
    )
    agy_item = next(entry for entry in agy_to_codex if entry.key == "agy_terminal_sandbox")
    assert agy_item.status == "unsupported"


def test_codex_client_detachment_keeps_slot_active_and_withholds_exit_menu(tmp_path: Path, monkeypatch) -> None:
    """Wrapper exit 0 while native Codex session is still running must not be treated as termination."""
    dispatcher, slot, worktree = _seed_slot_with_launch(tmp_path, provider="codex")
    monkeypatch.setattr(dispatcher_cli, "_native_argv", lambda _d, provider, session_id, **_kw: ["fake-codex", session_id])
    monkeypatch.setattr(
        dispatcher_cli, "_run_provider_process",
        lambda argv, **kwargs: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(dispatcher_cli, "detect_runtime_kind", lambda: "windows")
    monkeypatch.setattr(
        dispatcher, "observe_runtime_session",
        lambda _p, _e, _s: SimpleNamespace(
            process_liveness=ProcessLiveness.RUNNING,
            known_process_liveness=ProcessLiveness.RUNNING,
            attachment=AttachmentState.DETACHED,
            availability=EvidenceAvailability.COMPLETE,
            confidence=EvidenceConfidence.HIGH,
            process_session_match=MatchStatus.EXACT,
            session_identity_state=SessionIdentityState.EXACT,
        ),
    )

    out = StringIO()
    rc = dispatcher_cli._run_pane(
        dispatcher, slot_id=slot["slot_id"], launch_id=None,
        input_stream=StringIO("2\n"), output_stream=out,
    )
    assert rc == 0
    assert "still running in the background" in out.getvalue()
    assert "[2] Mark completed" not in out.getvalue()
    assert dispatcher.get_slot(gui="Knowledge-Memory", name="memory-core")["state"] == "active"
    events = dispatcher._rows(
        "SELECT payload_json FROM activity_events WHERE event_type = 'dispatcher.process_observed' ORDER BY rowid DESC LIMIT 1"
    )
    assert json.loads(events[0]["payload_json"])["outcome"] == "detached_still_running"


def test_reused_historical_session_switch_preview_refusal_and_authorized_execution(tmp_path: Path, monkeypatch) -> None:
    """Reusing a historical session without a prior destination launch record honors -d, -D, and exact argv."""
    dispatcher, slot, worktree = _seed_slot_with_launch(
        tmp_path,
        provider="codex",
        session_id="codex-current",
        settings={"sandbox": "workspace-write", "approval_policy": "on-request", "reasoning_effort": "high"},
    )
    dispatcher.attach_session(
        gui="Knowledge-Memory", name="memory-core", provider="agy", session_id="agy-prior",
        cwd=str(worktree), apply=True,
    )
    dispatcher.attach_session(
        gui="Knowledge-Memory", name="memory-core", provider="codex", session_id="codex-current",
        cwd=str(worktree), apply=True,
    )
    invoked: list[list[str]] = []
    monkeypatch.setattr(dispatcher_cli, "_native_argv",
                        lambda _d, provider, session_id, **_kw: [f"fake-{provider}", session_id, *(_kw.get("native_args") or ())])
    monkeypatch.setattr(dispatcher_cli, "_run_provider_process",
                        lambda argv, **kwargs: invoked.append(list(argv)) or SimpleNamespace(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(dispatcher_cli, "detect_runtime_kind", lambda: "windows")

    parser = build_parser()
    out = StringIO()
    assert dispatch(parser.parse_args([
        "-H", str(dispatcher.home_dir), "-j", "switch",
        "-g", "Knowledge-Memory", "-n", "memory-core", "-p", "agy", "-r", "-d",
    ]), parser, input_stream=StringIO(), output_stream=out) == 0
    preview = json.loads(out.getvalue())["launch_preview"]
    assert preview["destination_policy"]["authorization_required"] is True

    with pytest.raises(ContinuityError, match="accept-destination-defaults"):
        dispatch(parser.parse_args([
            "-H", str(dispatcher.home_dir), "switch",
            "-g", "Knowledge-Memory", "-n", "memory-core", "-p", "agy", "-r", "-a",
        ]), parser, input_stream=StringIO(), output_stream=StringIO())
    assert invoked == []

    assert dispatch(parser.parse_args([
        "-H", str(dispatcher.home_dir), "switch",
        "-g", "Knowledge-Memory", "-n", "memory-core", "-p", "agy", "-r", "-D", "-a",
    ]), parser, input_stream=StringIO(), output_stream=StringIO()) == 0
    assert invoked == [["fake-agy", "agy-prior", "--effort", "high"]]
    assert dispatcher.get_slot(gui="Knowledge-Memory", name="memory-core")["current"]["native_session_id"] == "agy-prior"


def test_direct_and_interactive_provider_switch_produce_identical_argv_and_context(tmp_path: Path, monkeypatch) -> None:
    """Direct `llmd switch -D` and interactive exit-menu option 4 produce identical final argv and portable context."""
    def run_direct(root: Path):
        dispatcher, slot, worktree = _seed_slot_with_launch(
            root,
            settings={"sandbox": "workspace-write", "approval_policy": "on-request", "reasoning_effort": "high", "search": True},
        )
        invoked: list[list[str]] = []
        monkeypatch.setattr(dispatcher_cli, "_native_argv",
                            lambda _d, provider, session_id, **_kw: [f"fake-{provider}", session_id or "<new>", *(_kw.get("native_args") or ())])
        monkeypatch.setattr(dispatcher_cli, "_bootstrap_native_argv",
                            lambda _d, provider, **_kw: [f"fake-{provider}-bootstrap", "--print", "READY"])
        monkeypatch.setattr(dispatcher_cli, "_run_provider_process",
                            lambda argv, **kwargs: invoked.append(list(argv)) or (
                                SimpleNamespace(returncode=0, stdout=json.dumps({"conversation_id": "agy-parity", "status": "SUCCESS", "response": "READY"}), stderr="")
                                if "--print" in argv else SimpleNamespace(returncode=0, stdout="", stderr="")
                            ))
        monkeypatch.setattr(dispatcher_cli, "detect_runtime_kind", lambda: "windows")
        monkeypatch.setattr(
            DispatcherService, "observe_runtime_session",
            lambda _self, _p, _e, _s: SimpleNamespace(
                process_liveness=ProcessLiveness.EXITED,
                known_process_liveness=ProcessLiveness.EXITED,
                process_availability=EvidenceAvailability.COMPLETE,
                identity_conflict=False,
                evidence_conflict=False,
            ),
        )
        parser = build_parser()
        assert dispatch(parser.parse_args([
            "-H", str(dispatcher.home_dir), "switch",
            "-g", "Knowledge-Memory", "-n", "memory-core", "-p", "agy", "-D", "-a",
        ]), parser, input_stream=StringIO(), output_stream=StringIO()) == 0
        updated = dispatcher.get_slot(gui="Knowledge-Memory", name="memory-core")
        ctx = dispatcher.get_portable_launch_context(
            slot_id=slot["slot_id"], provider="agy",
            environment_id=updated["current"]["environment_id"], session_id="agy-parity",
        )
        return invoked[-1], ctx["semantic_settings"], ctx["destination_policy"]

    def run_interactive(root: Path):
        dispatcher, slot, worktree = _seed_slot_with_launch(
            root,
            settings={"sandbox": "workspace-write", "approval_policy": "on-request", "reasoning_effort": "high", "search": True},
        )
        invoked: list[list[str]] = []
        monkeypatch.setattr(dispatcher_cli, "_native_argv",
                            lambda _d, provider, session_id, **_kw: [f"fake-{provider}", session_id or "<new>", *(_kw.get("native_args") or ())])
        monkeypatch.setattr(dispatcher_cli, "_bootstrap_native_argv",
                            lambda _d, provider, **_kw: [f"fake-{provider}-bootstrap", "--print", "READY"])
        monkeypatch.setattr(dispatcher_cli, "_run_provider_process",
                            lambda argv, **kwargs: invoked.append(list(argv)) or (
                                SimpleNamespace(returncode=0, stdout=json.dumps({"conversation_id": "agy-parity", "status": "SUCCESS", "response": "READY"}), stderr="")
                                if "--print" in argv else SimpleNamespace(returncode=0, stdout="", stderr="")
                            ))
        monkeypatch.setattr(dispatcher_cli, "detect_runtime_kind", lambda: "windows")
        monkeypatch.setattr(
            DispatcherService, "observe_runtime_session",
            lambda _self, _p, _e, _s: SimpleNamespace(
                process_liveness=ProcessLiveness.EXITED,
                known_process_liveness=ProcessLiveness.EXITED,
                process_availability=EvidenceAvailability.COMPLETE,
                identity_conflict=False,
                evidence_conflict=False,
            ),
        )
        parser = build_parser()
        assert dispatch(parser.parse_args([
            "-H", str(dispatcher.home_dir), "continue",
            "-g", "Knowledge-Memory", "-n", "memory-core",
        ]), parser, input_stream=StringIO("4\n2\ny\ny\n1\n"), output_stream=StringIO()) == 0
        updated = dispatcher.get_slot(gui="Knowledge-Memory", name="memory-core")
        ctx = dispatcher.get_portable_launch_context(
            slot_id=slot["slot_id"], provider="agy",
            environment_id=updated["current"]["environment_id"], session_id="agy-parity",
        )
        return invoked[-1], ctx["semantic_settings"], ctx["destination_policy"]

    direct_res = run_direct(tmp_path / "direct")
    interactive_res = run_interactive(tmp_path / "interactive")
    assert direct_res == interactive_res


def test_switch_restart_recovery_preserves_pending_launch_and_blocks_duplicate_launch(tmp_path: Path, monkeypatch) -> None:
    """Interrupted switch after bootstrap leaves pending launch recoverable and blocks duplicate launch."""
    dispatcher, slot, worktree = _seed_slot_with_launch(
        tmp_path,
        settings={"sandbox": "workspace-write", "approval_policy": "on-request"},
    )
    monkeypatch.setattr(dispatcher_cli, "_bootstrap_native_argv",
                        lambda _d, provider, **_kw: [f"fake-{provider}-bootstrap", "--print", "READY"])
    monkeypatch.setattr(dispatcher_cli, "_native_argv",
                        lambda _d, provider, session_id, **_kw: [f"fake-{provider}", session_id or "<new>"])
    monkeypatch.setattr(dispatcher_cli, "detect_runtime_kind", lambda: "windows")

    def failing_run(argv, **kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr(dispatcher_cli, "_run_provider_process", failing_run)
    parser = build_parser()
    with pytest.raises(KeyboardInterrupt):
        dispatch(parser.parse_args([
            "-H", str(dispatcher.home_dir), "switch",
            "-g", "Knowledge-Memory", "-n", "memory-core", "-p", "agy", "-D", "-a",
        ]), parser, input_stream=StringIO(), output_stream=StringIO())

    pending = dispatcher.list_pending_launches(gui="Knowledge-Memory")
    assert len(pending) == 1
    with pytest.raises(ContinuityError, match="unresolved"):
        dispatch(parser.parse_args([
            "-H", str(dispatcher.home_dir), "continue",
            "-g", "Knowledge-Memory", "-n", "memory-core",
        ]), parser, input_stream=StringIO(), output_stream=StringIO())


def test_reasoning_effort_value_domain_is_checked_before_translation() -> None:
    """Unverified reasoning_effort values must not be blindly forwarded across providers."""
    _, agy_to_codex = resolve_portable_launch_context(
        {"provider": "agy", "semantic_settings": {"reasoning_effort": "max"}},
        "codex",
        capabilities=VERIFIED_CAPABILITIES,
    )
    effort_item = next(item for item in agy_to_codex if item.key == "reasoning_effort")
    assert effort_item.status == "unsupported"
    assert "verified value domain" in (effort_item.reason or "")

    _, claude_unknown = resolve_portable_launch_context(
        {"provider": "codex", "semantic_settings": {"reasoning_effort": "minimal"}},
        "claude",
        capabilities=VERIFIED_CAPABILITIES,
    )
    assert next(item for item in claude_unknown if item.key == "reasoning_effort").status == "unsupported"


def test_informed_destination_policy_and_no_non_material_reconstruction_across_roundtrip(
    tmp_path: Path, monkeypatch,
) -> None:
    """Informed preview discloses scope/verification, and discarded non-material search is not reconstructed later."""
    dispatcher, slot, worktree = _seed_slot_with_launch(
        tmp_path,
        provider="codex",
        session_id="codex-initial",
        settings={
            "sandbox": "workspace-write",
            "approval_policy": "on-request",
            "reasoning_effort": "high",
            "search": True,
        },
        workflow_type=None,
    )
    invoked: list[list[str]] = []

    def fake_run(argv, **kwargs):
        invoked.append(list(argv))
        if "--print" in argv:
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({
                    "conversation_id": "agy-roundtrip",
                    "thread_id": "codex-roundtrip",
                    "type": "thread.started",
                    "status": "SUCCESS",
                    "response": "READY",
                }),
                stderr="",
            )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(dispatcher_cli, "_native_argv",
                        lambda _d, provider, session_id, **_kw: [f"fake-{provider}", session_id or "<new>", *(_kw.get("native_args") or ())])
    monkeypatch.setattr(dispatcher_cli, "_bootstrap_native_argv",
                        lambda _d, provider, **_kw: [f"fake-{provider}-bootstrap", "--print", "READY"])
    monkeypatch.setattr(dispatcher_cli, "_extract_bootstrap_session_id",
                        lambda provider, _stdout: f"{provider}-roundtrip")
    monkeypatch.setattr(dispatcher_cli, "_run_provider_process", fake_run)
    monkeypatch.setattr(dispatcher_cli, "detect_runtime_kind", lambda: "windows")

    parser = build_parser()
    preview_out = StringIO()
    assert dispatch(parser.parse_args([
        "-H", str(dispatcher.home_dir), "-j", "switch",
        "-g", "Knowledge-Memory", "-n", "memory-core", "-p", "agy", "-d",
    ]), parser, input_stream=StringIO(), output_stream=preview_out) == 0
    policy = json.loads(preview_out.getvalue())["launch_preview"]["destination_policy"]
    assert policy["authorization_scope"] == "destination_defaults_only"
    assert "not verified effective" in policy["effective_policy_verification"]
    assert {item["key"] for item in policy["material_source_settings"]} == {"filesystem", "approval"}
    assert policy["requested_destination_settings"] == {}

    # -D must not bypass invalid -C directory validation.
    with pytest.raises(ContinuityError, match="does not exist"):
        dispatch(parser.parse_args([
            "-H", str(dispatcher.home_dir), "switch",
            "-g", "Knowledge-Memory", "-n", "memory-core", "-p", "agy", "-C", str(tmp_path / "missing-dir"), "-D", "-a",
        ]), parser, input_stream=StringIO(), output_stream=StringIO())

    # Execute codex -> agy with -D; persisted context must strip unsupported `search`.
    assert dispatch(parser.parse_args([
        "-H", str(dispatcher.home_dir), "switch",
        "-g", "Knowledge-Memory", "-n", "memory-core", "-p", "agy", "-D", "-a",
    ]), parser, input_stream=StringIO(), output_stream=StringIO()) == 0
    agy_slot = dispatcher.get_slot(gui="Knowledge-Memory", name="memory-core")
    agy_ctx = dispatcher.get_portable_launch_context(
        slot_id=slot["slot_id"], provider="agy",
        environment_id=agy_slot["current"]["environment_id"], session_id="agy-roundtrip",
    )
    assert "search" not in agy_ctx["semantic_settings"]

    # Subsequent agy -> codex switch must not reconstruct `--search` from the discarded Codex setting.
    assert dispatch(parser.parse_args([
        "-H", str(dispatcher.home_dir), "switch",
        "-g", "Knowledge-Memory", "-n", "memory-core", "-p", "codex", "-a",
    ]), parser, input_stream=StringIO(), output_stream=StringIO()) == 0
    assert "--search" not in invoked[-1]
    assert "model_reasoning_effort=high" in invoked[-1]


def test_unclassified_config_and_unknown_options_are_material_not_harmless(tmp_path: Path, monkeypatch) -> None:
    """Unknown native options or config keys must not be silently dropped without -D authorization."""
    dispatcher, slot, worktree = _seed_slot_with_launch(
        tmp_path,
        provider="codex",
        settings={"configuration_keys": ["network_access"], "reasoning_effort": "high"},
        workflow_type=None,
    )
    monkeypatch.setattr(dispatcher_cli, "detect_runtime_kind", lambda: "windows")
    parser = build_parser()
    with pytest.raises(ContinuityError, match="accept-destination-defaults"):
        dispatch(parser.parse_args([
            "-H", str(dispatcher.home_dir), "switch",
            "-g", "Knowledge-Memory", "-n", "memory-core", "-p", "agy", "-a",
        ]), parser, input_stream=StringIO(), output_stream=StringIO())


def test_codex_unknown_liveness_on_exit_zero_is_explicitly_classified(tmp_path: Path, monkeypatch) -> None:
    """Codex exit 0 with UNKNOWN/AMBIGUOUS/unavailable liveness must block unsafe menu transitions."""
    for obs in (
        SimpleNamespace(
            process_liveness=ProcessLiveness.UNKNOWN,
            known_process_liveness=ProcessLiveness.UNKNOWN,
            process_availability=EvidenceAvailability.PARTIAL,
            identity_conflict=False,
            evidence_conflict=False,
        ),
        SimpleNamespace(
            process_liveness=ProcessLiveness.AMBIGUOUS,
            known_process_liveness=ProcessLiveness.AMBIGUOUS,
            process_availability=EvidenceAvailability.COMPLETE,
            identity_conflict=False,
            evidence_conflict=False,
        ),
        None,
    ):
        sub_dir = tmp_path / f"case_{getattr(getattr(obs, 'process_liveness', None), 'value', 'none')}"
        dispatcher, slot, worktree = _seed_slot_with_launch(sub_dir, provider="codex")
        monkeypatch.setattr(dispatcher_cli, "_native_argv", lambda _d, provider, session_id, **_kw: ["fake-codex", session_id])
        monkeypatch.setattr(
            dispatcher_cli, "_run_provider_process",
            lambda argv, **kwargs: SimpleNamespace(returncode=0, stdout="", stderr=""),
        )
        monkeypatch.setattr(dispatcher_cli, "detect_runtime_kind", lambda: "windows")
        monkeypatch.setattr(dispatcher, "observe_runtime_session", lambda _p, _e, _s, o=obs: o)

        out = StringIO()
        rc = dispatcher_cli._run_pane(
            dispatcher, slot_id=slot["slot_id"], launch_id=None,
            input_stream=StringIO("2\n4\n1\n"), output_stream=out,
        )
        assert rc == 0
        assert "unknown/ambiguous runtime liveness" in out.getvalue()
        assert "Unsafe lifecycle transitions ([2]-[6]) are blocked" in out.getvalue()
        assert "Refused: cannot complete, deactivate, or switch" in out.getvalue()
        assert dispatcher.get_slot(gui="Knowledge-Memory", name="memory-core")["state"] == "active"
        events = dispatcher._rows(
            "SELECT payload_json FROM activity_events WHERE event_type = 'dispatcher.process_observed' ORDER BY rowid DESC LIMIT 1"
        )
        payload = json.loads(events[0]["payload_json"])
        assert payload["outcome"] == "wrapper_exited_liveness_unknown"
        assert "shared-daemon task termination" in payload["detail"]


def test_interactive_exit_menu_historical_reuse_consolidated_informed_prompt(tmp_path: Path, monkeypatch) -> None:
    """Interactive option 4 reuse with both invocation and persisted material settings uses one informed prompt."""
    dispatcher, slot, worktree = _seed_slot_with_launch(
        tmp_path,
        provider="codex",
        session_id="codex-current",
        settings={"sandbox": "workspace-write", "approval_policy": "on-request", "reasoning_effort": "high"},
        workflow_type=None,
    )
    dispatcher.attach_session(
        gui="Knowledge-Memory", name="memory-core", provider="agy", session_id="agy-prior",
        cwd=str(worktree), apply=True,
    )
    dispatcher.attach_session(
        gui="Knowledge-Memory", name="memory-core", provider="codex", session_id="codex-current",
        cwd=str(worktree), apply=True,
    )
    invoked: list[list[str]] = []
    monkeypatch.setattr(dispatcher_cli, "_native_argv",
                        lambda _d, provider, session_id, **_kw: [f"fake-{provider}", session_id, *(_kw.get("native_args") or ())])
    monkeypatch.setattr(dispatcher_cli, "_run_provider_process",
                        lambda argv, **kwargs: invoked.append(list(argv)) or SimpleNamespace(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(dispatcher_cli, "detect_runtime_kind", lambda: "windows")
    monkeypatch.setattr(
        DispatcherService, "observe_runtime_session",
        lambda _self, _p, _e, _s: SimpleNamespace(
            process_liveness=ProcessLiveness.EXITED,
            known_process_liveness=ProcessLiveness.EXITED,
            process_availability=EvidenceAvailability.COMPLETE,
            identity_conflict=False,
            evidence_conflict=False,
        ),
    )

    out = StringIO()
    rc = dispatcher_cli._switch_after_exit(
        dispatcher,
        dispatcher.get_slot(gui="Knowledge-Memory", name="memory-core"),
        "agy",
        input_stream=StringIO("r\ny\n1\n"),
        output_stream=out,
        native_args=["--sandbox", "workspace-write", "--ask-for-approval", "on-request", "--config", "model_reasoning_effort=high"],
    )
    assert rc == 0
    assert out.getvalue().count("Continue with AGY destination defaults? [y/N]") == 1
    assert "filesystem='workspace-write'" in out.getvalue()
    assert "approval='on-request'" in out.getvalue()
    assert "Authorization scope:" in out.getvalue()
    assert invoked == [["fake-agy", "agy-prior", "--effort", "high"]]


def test_real_runtime_discovery_complete_not_observed_allows_switch_without_lockout(
    tmp_path: Path, monkeypatch,
) -> None:
    """Real RuntimeDiscovery with COMPLETE empty inventory yields NOT_OBSERVED and permits switching."""
    from datetime import UTC, datetime

    from agent_continuity.runtime_discovery import ProcessInventory, PsutilProcessEnumerator

    dispatcher, slot, worktree = _seed_slot_with_launch(
        tmp_path,
        provider="codex",
        settings={"sandbox": "workspace-write", "approval_policy": "on-request", "reasoning_effort": "high"},
        workflow_type=None,
    )
    monkeypatch.setattr(
        PsutilProcessEnumerator, "enumerate_processes",
        lambda _self: ProcessInventory(
            records=(),
            availability=EvidenceAvailability.COMPLETE,
            captured_at=datetime.now(UTC),
        ),
    )
    invoked: list[list[str]] = []

    def fake_run(argv, **kwargs):
        invoked.append(list(argv))
        if "--print" in argv:
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"conversation_id": "agy-real-obs", "status": "SUCCESS", "response": "READY"}),
                stderr="",
            )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(dispatcher_cli, "_native_argv",
                        lambda _d, provider, session_id, **_kw: [f"fake-{provider}", session_id, *(_kw.get("native_args") or ())])
    monkeypatch.setattr(dispatcher_cli, "_bootstrap_native_argv",
                        lambda _d, provider, **_kw: [f"fake-{provider}-bootstrap", "--print", "READY"])
    monkeypatch.setattr(dispatcher_cli, "_run_provider_process", fake_run)
    monkeypatch.setattr(dispatcher_cli, "detect_runtime_kind", lambda: "windows")

    out = StringIO()
    rc = dispatcher_cli._run_pane(
        dispatcher, slot_id=slot["slot_id"], launch_id=None,
        input_stream=StringIO("4\n2\ny\ny\n1\n"), output_stream=out,
    )
    assert rc == 0
    assert "LLMD exit summary - normal (exit 0)" in out.getvalue()
    assert invoked[-1] == ["fake-agy", "agy-real-obs", "--effort", "high"]
    codex_events = dispatcher._rows(
        "SELECT payload_json FROM activity_events WHERE event_type = 'dispatcher.process_observed' AND provider = 'codex' ORDER BY rowid DESC LIMIT 1"
    )
    codex_payload = json.loads(codex_events[0]["payload_json"])
    assert codex_payload["outcome"] == "normal_exit"
    assert "shared-daemon background task state is unverified without D2-04/D5" in codex_payload["detail"]


def test_real_runtime_discovery_partial_blocks_direct_switch_reuse_and_start_new_until_evidenced(
    tmp_path: Path, monkeypatch,
) -> None:
    """Real RuntimeDiscovery PARTIAL->UNKNOWN persists across restart and blocks switch/reuse/start -N until COMPLETE."""
    from datetime import UTC, datetime

    from agent_continuity.runtime_discovery import ProcessInventory, PsutilProcessEnumerator

    dispatcher, slot, worktree = _seed_slot_with_launch(
        tmp_path,
        provider="codex",
        session_id="codex-unproven",
        settings={"sandbox": "workspace-write", "approval_policy": "on-request", "reasoning_effort": "high"},
        workflow_type=None,
    )
    dispatcher.attach_session(
        gui="Knowledge-Memory", name="memory-core", provider="agy", session_id="agy-hist",
        cwd=str(worktree), apply=True,
    )
    dispatcher.attach_session(
        gui="Knowledge-Memory", name="memory-core", provider="codex", session_id="codex-unproven",
        cwd=str(worktree), apply=True,
    )
    availability_mode = {"value": EvidenceAvailability.PARTIAL}
    monkeypatch.setattr(
        PsutilProcessEnumerator, "enumerate_processes",
        lambda _self: ProcessInventory(
            records=(),
            availability=availability_mode["value"],
            captured_at=datetime.now(UTC),
        ),
    )
    monkeypatch.setattr(dispatcher_cli, "_native_argv",
                        lambda _d, provider, session_id, **_kw: [f"fake-{provider}", session_id, *(_kw.get("native_args") or ())])
    monkeypatch.setattr(dispatcher_cli, "_bootstrap_native_argv",
                        lambda _d, provider, **_kw: [f"fake-{provider}-bootstrap", "--print", "READY"])
    monkeypatch.setattr(
        dispatcher_cli, "_run_provider_process",
        lambda argv, **kwargs: (
            SimpleNamespace(returncode=0, stdout=json.dumps({"conversation_id": "agy-unblocked", "status": "SUCCESS", "response": "READY"}), stderr="")
            if "--print" in argv else SimpleNamespace(returncode=0, stdout="", stderr="")
        ),
    )
    monkeypatch.setattr(dispatcher_cli, "detect_runtime_kind", lambda: "windows")

    out = StringIO()
    assert dispatcher_cli._run_pane(
        dispatcher, slot_id=slot["slot_id"], launch_id=None,
        input_stream=StringIO("4\n1\n"), output_stream=out,
    ) == 0
    assert "LLMD exit summary - normal (exit 0)" in out.getvalue()
    assert "unknown/ambiguous runtime liveness" in out.getvalue()
    assert "Refused: cannot complete, deactivate, or switch" in out.getvalue()

    # Simulate fresh process / restart after wrapper locks are released.
    parser = build_parser()
    for cmd in (
        ["-H", str(dispatcher.home_dir), "switch", "-g", "Knowledge-Memory", "-n", "memory-core", "-p", "agy", "-D", "-a"],
        ["-H", str(dispatcher.home_dir), "switch", "-g", "Knowledge-Memory", "-n", "memory-core", "-p", "agy", "-r", "-D", "-a"],
        ["-H", str(dispatcher.home_dir), "start", "Knowledge-Memory", "memory-core", "-p", "codex", "-N", "-a"],
    ):
        with pytest.raises(ContinuityError, match="termination remains unproven"):
            dispatch(parser.parse_args(cmd), parser, input_stream=StringIO(), output_stream=StringIO())

    # Once real RuntimeDiscovery achieves COMPLETE inventory with NOT_OBSERVED, switching is unblocked.
    availability_mode["value"] = EvidenceAvailability.COMPLETE
    assert dispatch(parser.parse_args([
        "-H", str(dispatcher.home_dir), "switch",
        "-g", "Knowledge-Memory", "-n", "memory-core", "-p", "agy", "-D", "-a",
    ]), parser, input_stream=StringIO(), output_stream=StringIO()) == 0
    assert dispatcher.get_slot(gui="Knowledge-Memory", name="memory-core")["current"]["native_session_id"] == "agy-unblocked"


def test_real_runtime_discovery_positive_detachment_records_detached_and_blocks_switch(
    tmp_path: Path, monkeypatch,
) -> None:
    """Real RuntimeDiscovery observing a live codex process records detached_still_running and blocks switch."""
    from datetime import UTC, datetime

    from agent_continuity.runtime_discovery import (
        ProcessIdentity,
        ProcessInventory,
        ProcessRecord,
        PsutilProcessEnumerator,
    )

    dispatcher, slot, worktree = _seed_slot_with_launch(
        tmp_path,
        provider="codex",
        session_id="codex-live-bg",
        workflow_type=None,
    )
    monkeypatch.setattr(
        PsutilProcessEnumerator, "enumerate_processes",
        lambda _self: ProcessInventory(
            records=(
                ProcessRecord(
                    identity=ProcessIdentity(pid=4242, creation_time_ns=1000),
                    parent_pid=1,
                    image_name="codex.exe",
                    argv=("codex.exe", "resume", "codex-live-bg"),
                ),
            ),
            availability=EvidenceAvailability.COMPLETE,
            captured_at=datetime.now(UTC),
        ),
    )
    monkeypatch.setattr(dispatcher_cli, "_native_argv", lambda _d, provider, session_id, **_kw: ["fake-codex", session_id])
    monkeypatch.setattr(
        dispatcher_cli, "_run_provider_process",
        lambda argv, **kwargs: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(dispatcher_cli, "detect_runtime_kind", lambda: "windows")

    out = StringIO()
    rc = dispatcher_cli._run_pane(
        dispatcher, slot_id=slot["slot_id"], launch_id=None,
        input_stream=StringIO("2\n"), output_stream=out,
    )
    assert rc == 0
    assert "LLMD exit summary - detached_still_running (exit 0)" in out.getvalue()
    assert "still running in the background" in out.getvalue()
    parser = build_parser()
    with pytest.raises(ContinuityError, match="still running"):
        dispatch(parser.parse_args([
            "-H", str(dispatcher.home_dir), "switch",
            "-g", "Knowledge-Memory", "-n", "memory-core", "-p", "agy", "-D", "-a",
        ]), parser, input_stream=StringIO(), output_stream=StringIO())
