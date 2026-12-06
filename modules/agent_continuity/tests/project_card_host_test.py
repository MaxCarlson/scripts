"""Qualification tests for P3D Stage 1 Dispatcher-owned offline project-card host integration."""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from agent_continuity.dispatcher import DispatcherService
from agent_continuity.dispatcher_cli import main as dispatcher_cli_main
from agent_continuity.project_card_host import (
    HostProjectCardGrant,
    HostProjectCardPolicy,
    canonicalize_repo_path,
)
from agent_continuity.workflows import ResourceStatus, WorkflowResourceBridge

_MEMORY_WORKTREE_SRC = Path(
    r"C:\Users\mcarls\src\llm-agent-toolkit\.worktree\agent-memory-p3d-stage1-20261202\modules\agent_memory"
)


@pytest.fixture(scope="module")
def memory_api():
    """Load Memory-owned P3D Stage 1 interfaces from the qualified candidate worktree if needed."""
    added_path = False
    saved_modules: dict[str, Any] = {}
    try:
        import agent_memory.project_card  # noqa: F401
    except ImportError:
        if not (_MEMORY_WORKTREE_SRC / "agent_memory" / "project_card.py").is_file():
            pytest.skip("Qualified agent_memory P3D Stage 1 worktree is not present locally.")
        sys.path.insert(0, str(_MEMORY_WORKTREE_SRC))
        added_path = True
        for mod_name in list(sys.modules):
            if mod_name == "agent_memory" or mod_name.startswith("agent_memory."):
                saved_modules[mod_name] = sys.modules.pop(mod_name)
        importlib.invalidate_caches()
    from agent_memory import (
        NoteStore,
        ProjectCardGrant,
        ProjectCardLaunchContext,
        ProjectCardPrivacyPolicy,
        ProjectCardSession,
    )
    from agent_memory.provenance import ClaimClass, capture_provenance

    try:
        yield {
            "NoteStore": NoteStore,
            "ProjectCardGrant": ProjectCardGrant,
            "ProjectCardLaunchContext": ProjectCardLaunchContext,
            "ProjectCardPrivacyPolicy": ProjectCardPrivacyPolicy,
            "ProjectCardSession": ProjectCardSession,
            "ClaimClass": ClaimClass,
            "capture_provenance": capture_provenance,
        }
    finally:
        if added_path:
            if str(_MEMORY_WORKTREE_SRC) in sys.path:
                sys.path.remove(str(_MEMORY_WORKTREE_SRC))
            for mod_name in list(sys.modules):
                if mod_name == "agent_memory" or mod_name.startswith("agent_memory."):
                    sys.modules.pop(mod_name, None)
            sys.modules.update(saved_modules)
            importlib.invalidate_caches()


def _init_git_repo(repo_dir: Path, *, rel_file: str = "README.md", content: str = "hello\n") -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    target = repo_dir / rel_file
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True, text=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)
    return canonicalize_repo_path(repo_dir)


def _create_synthetic_card(
    memory_api: dict[str, Any],
    *,
    memory_root: Path,
    repo_path: Path,
    project: str,
    title: str = "Synthetic Project Card",
    secret_marker: str = "SYNTHETIC_CARD_BODY_MARKER_ALPHA",
    rel_file: str = "README.md",
    review_required: bool = False,
) -> tuple[str, str]:
    store = memory_api["NoteStore"](root=memory_root)
    prov = memory_api["capture_provenance"](
        repo_path,
        [rel_file],
        claim_class=memory_api["ClaimClass"].OBSERVED,
        source_scope_complete=True,
    )
    body = (
        f"What: {secret_marker} summary for {project}\n"
        f"Where: {repo_path.name}/{rel_file}\n"
        "Owners: synthetic-owner\n"
        "Key decisions: offline-only stage 1 validation\n"
        "Links: docs/README.md\n"
    )
    note = store.create_note(
        kind="code_note",
        project=project,
        title=title,
        body=body,
        tags=["project_card"],
        files=[rel_file],
        provenance=prov,
        review_required=review_required,
        created_by="synthetic-curator",
    )
    repo_id = str(prov.repository_id)
    return note.id, repo_id


def _setup_slot_and_launch(
    home_dir: Path,
    *,
    provider: str = "codex",
    cwd: Path,
    policy: HostProjectCardPolicy | None = None,
    workflow_bridge: Any = None,
) -> tuple[DispatcherService, str, str, str]:
    dispatcher = DispatcherService(home_dir=home_dir, workflow_bridge=workflow_bridge, project_card_policy=policy)
    dispatcher.create_gui("P3D-GUI", apply=True)
    dispatcher.create_slot(gui="P3D-GUI", name="worker-1", apply=True)
    slot = dispatcher.get_slot(gui="P3D-GUI", name="worker-1")
    slot_id = slot["slot_id"]
    launch = dispatcher.begin_launch(
        gui="P3D-GUI",
        name="worker-1",
        provider=provider,
        cwd=str(cwd),
        apply=True,
    )
    details = launch["details"]
    return dispatcher, slot_id, details["launch_id"], details["environment_id"]


class _StaticWorkflowBridge(WorkflowResourceBridge):
    def __init__(self, content: str = "Mandatory workflow instruction.") -> None:
        self._content = content

    def list_resources(
        self, provider: str, runtime: str, *, selection: str = "standard"
    ) -> list[dict[str, Any]]:
        import hashlib

        digest = hashlib.sha256(self._content.encode("utf-8")).hexdigest()
        return [
            {
                "schema_version": 1,
                "selection": selection,
                "resource_id": "workflow.common",
                "revision": digest[:12],
                "digest": digest,
                "path": "instructions/workflow-common.snippet.md",
                "content": self._content,
                "installed": True,
                "callable": True,
                "runtime_verified": False,
                "supported": provider in {"codex", "agy"},
                "detail": None,
            }
        ]


def test_default_deny_and_fresh_execution_composition_keeps_body_out_of_events(
    tmp_path: Path, memory_api: dict[str, Any]
) -> None:
    repo = _init_git_repo(tmp_path / "repo-a")
    memory_root = tmp_path / "memory"
    marker = "SYNTHETIC_SECRET_MARKER_001"
    _note_id, repo_id = _create_synthetic_card(
        memory_api, memory_root=memory_root, repo_path=repo, project="proj-a", secret_marker=marker
    )
    home = tmp_path / "llmd-home"

    # 1. Default deny when policy is None
    disp_no_policy, slot_id, launch_id, env_id = _setup_slot_and_launch(home, cwd=repo, policy=None)
    disp_no_policy.assign_slot_project(slot_id=slot_id, project="proj-a", canonical_repo_path=repo, apply=True)
    denied = disp_no_policy.prepare_execution_project_card_advisory(
        slot_id=slot_id, launch_id=launch_id, provider="codex", environment_id=env_id, repo_path=repo
    )
    assert not denied.applied
    assert denied.status == "unavailable"
    assert "privacy_policy_missing" in denied.reason_codes

    # 2. Authorized execution composes framed advisory downstream of mandatory delivery_prompt
    home2 = tmp_path / "llmd-home-2"
    disp, slot_id2, launch_id2, env_id2 = _setup_slot_and_launch(home2, cwd=repo)
    principal = disp.project_card_principal(slot_id=slot_id2, provider="codex")
    policy = HostProjectCardPolicy(
        policy_id="pol-stage1-test",
        memory_root=memory_root,
        grants=(
            HostProjectCardGrant(
                project="proj-a",
                providers=("codex",),
                principals=(principal,),
                repository_ids=(repo_id,),
                worktree_paths=(str(repo),),
            ),
        ),
    )
    disp.project_card_policy = policy
    disp.assign_slot_project(slot_id=slot_id2, project="proj-a", canonical_repo_path=repo, apply=True)

    result = disp.prepare_execution_project_card_advisory(
        slot_id=slot_id2,
        launch_id=launch_id2,
        provider="codex",
        environment_id=env_id2,
        repo_path=repo,
        existing_delivery_prompt="[workflow.common@1]\nMandatory.",
    )
    assert result.applied is True
    assert result.status == "fresh"
    assert result.host_reservation_id == launch_id2
    assert result.confirmed_native_session_id is None
    assert result.delivery_prompt is not None
    assert result.delivery_prompt.startswith("[workflow.common@1]\nMandatory.\n\n[advisory-project-card ")
    assert marker in result.delivery_prompt
    assert result.total_delivered_chars == len(result.delivery_prompt)

    # Card body must NOT appear in registry events, spool files, or metadata_dict
    assert marker not in json.dumps(result.metadata_dict())
    events = disp._rows("SELECT payload_json FROM activity_events")
    assert all(marker not in row["payload_json"] for row in events)
    for spool_file in home2.rglob("*.json"):
        assert marker not in spool_file.read_text(encoding="utf-8", errors="ignore")

    # Confirmed native session identity is recorded separately from host reservation identity
    disp.confirm_project_card_native_session(
        slot_id=slot_id2,
        launch_id=launch_id2,
        provider="codex",
        environment_id=env_id2,
        confirmed_native_session_id="native-codex-123",
        advisory_result=result,
    )
    confirmed = disp._project_card_events_for_launch(launch_id2)
    assert confirmed[-1]["payload"]["host_reservation_id"] == launch_id2
    assert confirmed[-1]["payload"]["confirmed_native_session_id"] == "native-codex-123"


def test_cross_project_provider_worktree_and_model_override_isolation(
    tmp_path: Path, memory_api: dict[str, Any]
) -> None:
    repo_a = _init_git_repo(tmp_path / "repo-a")
    repo_b = _init_git_repo(tmp_path / "repo-b")
    memory_root = tmp_path / "memory"
    _note_a, repo_a_id = _create_synthetic_card(
        memory_api, memory_root=memory_root, repo_path=repo_a, project="proj-a", secret_marker="MARKER_A"
    )
    _note_b, _repo_b_id = _create_synthetic_card(
        memory_api, memory_root=memory_root, repo_path=repo_b, project="proj-b", secret_marker="MARKER_B"
    )

    home = tmp_path / "llmd-home"
    disp, slot_id, launch_codex, env_id = _setup_slot_and_launch(home, provider="codex", cwd=repo_a)
    principal_codex = disp.project_card_principal(slot_id=slot_id, provider="codex")
    disp.project_card_policy = HostProjectCardPolicy(
        policy_id="pol-iso",
        memory_root=memory_root,
        grants=(
            HostProjectCardGrant(
                project="proj-a",
                providers=("codex",),
                principals=(principal_codex,),
                repository_ids=(repo_a_id,),
                worktree_paths=(str(repo_a),),
            ),
        ),
    )
    disp.assign_slot_project(slot_id=slot_id, project="proj-a", canonical_repo_path=repo_a, apply=True)

    # 1. Model-controlled override rejected
    override_res = disp.prepare_execution_project_card_advisory(
        slot_id=slot_id,
        launch_id=launch_codex,
        provider="codex",
        environment_id=env_id,
        repo_path=repo_a,
        untrusted_overrides={"project": "proj-b"},
    )
    assert not override_res.applied
    assert override_res.status == "scope_denied"
    assert "model_override_rejected" in override_res.reason_codes

    # 2. Cross-worktree mismatch rejected
    disp.mark_launch_failed(launch_id=launch_codex, detail="reset for next test", apply=True)
    launch_wt = disp.begin_launch(
        gui="P3D-GUI", name="worker-1", provider="codex", environment_selector=env_id, cwd=str(repo_b), apply=True
    )["details"]["launch_id"]
    wt_res = disp.prepare_execution_project_card_advisory(
        slot_id=slot_id, launch_id=launch_wt, provider="codex", environment_id=env_id, repo_path=repo_b
    )
    assert not wt_res.applied
    assert wt_res.status == "scope_denied"
    assert "worktree_binding_mismatch" in wt_res.reason_codes

    # 3. Provider switching (codex -> agy) denied without agy grant; claude unsupported
    disp.mark_launch_failed(launch_id=launch_wt, detail="reset", apply=True)
    launch_agy = disp.begin_launch(
        gui="P3D-GUI", name="worker-1", provider="agy", environment_selector=env_id, cwd=str(repo_a), apply=True
    )["details"]["launch_id"]
    agy_res = disp.prepare_execution_project_card_advisory(
        slot_id=slot_id, launch_id=launch_agy, provider="agy", environment_id=env_id, repo_path=repo_a
    )
    assert not agy_res.applied
    assert agy_res.status == "scope_denied"
    assert "authorization_denied" in agy_res.reason_codes

    disp.mark_launch_failed(launch_id=launch_agy, detail="reset", apply=True)
    launch_claude = disp.begin_launch(
        gui="P3D-GUI", name="worker-1", provider="claude", environment_selector=env_id, cwd=str(repo_a), apply=True
    )["details"]["launch_id"]
    claude_res = disp.prepare_execution_project_card_advisory(
        slot_id=slot_id, launch_id=launch_claude, provider="claude", environment_id=env_id, repo_path=repo_a
    )
    assert not claude_res.applied
    assert claude_res.status == "unsupported"
    assert "unsupported_provider_delivery_path" in claude_res.reason_codes


def test_stale_revoked_closed_and_reauth_failure_omit_body(
    tmp_path: Path, memory_api: dict[str, Any]
) -> None:
    repo = _init_git_repo(tmp_path / "repo-stale")
    memory_root = tmp_path / "memory"
    _note_id, repo_id = _create_synthetic_card(
        memory_api, memory_root=memory_root, repo_path=repo, project="proj-stale", secret_marker="STALE_MARKER"
    )
    home = tmp_path / "llmd-home"
    disp, slot_id, launch1, env_id = _setup_slot_and_launch(home, cwd=repo)
    principal = disp.project_card_principal(slot_id=slot_id, provider="codex")
    disp.project_card_policy = HostProjectCardPolicy(
        policy_id="pol-stale",
        memory_root=memory_root,
        grants=(
            HostProjectCardGrant(
                project="proj-stale",
                providers=("codex",),
                principals=(principal,),
                repository_ids=(repo_id,),
            ),
        ),
    )
    disp.assign_slot_project(slot_id=slot_id, project="proj-stale", canonical_repo_path=repo, apply=True)

    # 1. Modify tracked file so card becomes suspect/stale
    (repo / "README.md").write_text("modified content\n", encoding="utf-8")
    stale_res = disp.prepare_execution_project_card_advisory(
        slot_id=slot_id, launch_id=launch1, provider="codex", environment_id=env_id, repo_path=repo
    )
    assert not stale_res.applied
    assert stale_res.status == "stale"
    assert "STALE_MARKER" not in (stale_res.delivery_prompt or "")

    # Restore file and test lifecycle session close during read via session_hook
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    disp.mark_launch_failed(launch_id=launch1, detail="reset", apply=True)
    launch2 = disp.begin_launch(
        gui="P3D-GUI", name="worker-1", provider="codex", environment_selector=env_id, cwd=str(repo), apply=True
    )["details"]["launch_id"]
    closed_res = disp.prepare_execution_project_card_advisory(
        slot_id=slot_id,
        launch_id=launch2,
        provider="codex",
        environment_id=env_id,
        repo_path=repo,
        session_hook=lambda _s: disp.set_slot_state(gui="P3D-GUI", name="worker-1", state="inactive", apply=True),
    )
    assert not closed_res.applied
    assert closed_res.status == "revoked"
    assert "session_closed" in closed_res.reason_codes


def test_concurrent_claims_and_no_replay_after_restart_or_uncertain_submission(
    tmp_path: Path, memory_api: dict[str, Any]
) -> None:
    repo = _init_git_repo(tmp_path / "repo-conc")
    memory_root = tmp_path / "memory"
    _note_id, repo_id = _create_synthetic_card(
        memory_api, memory_root=memory_root, repo_path=repo, project="proj-conc", secret_marker="CONC_MARKER"
    )
    home = tmp_path / "llmd-home"
    disp, slot_id, launch_id, env_id = _setup_slot_and_launch(home, cwd=repo)
    principal = disp.project_card_principal(slot_id=slot_id, provider="codex")
    policy = HostProjectCardPolicy(
        policy_id="pol-conc",
        memory_root=memory_root,
        grants=(
            HostProjectCardGrant(
                project="proj-conc",
                providers=("codex",),
                principals=(principal,),
                repository_ids=(repo_id,),
            ),
        ),
    )
    disp.project_card_policy = policy
    disp.assign_slot_project(slot_id=slot_id, project="proj-conc", canonical_repo_path=repo, apply=True)

    def _attempt():
        return disp.prepare_execution_project_card_advisory(
            slot_id=slot_id, launch_id=launch_id, provider="codex", environment_id=env_id, repo_path=repo
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: _attempt(), range(2)))

    applied_count = sum(1 for r in results if r.applied)
    blocked_count = sum(1 for r in results if not r.applied and "disclosure_already_reserved" in r.reason_codes)
    assert applied_count == 1
    assert blocked_count == 1

    # Simulate uncertain submission + full process restart & SQLite rebuild
    disp.mark_project_card_submitted(
        slot_id=slot_id, launch_id=launch_id, provider="codex", environment_id=env_id, status="submitted_uncertain"
    )
    restarted = DispatcherService(home_dir=home, project_card_policy=policy)
    restarted.materializer.rebuild_from_spools()
    replay = restarted.prepare_execution_project_card_advisory(
        slot_id=slot_id, launch_id=launch_id, provider="codex", environment_id=env_id, repo_path=repo
    )
    assert not replay.applied
    assert "disclosure_already_reserved" in replay.reason_codes


def test_budget_exhaustion_preview_exclusion_and_optional_retrieval_failure(
    tmp_path: Path,
    memory_api: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    fake_provider_bin,
) -> None:
    repo = _init_git_repo(tmp_path / "repo-budget")
    memory_root = tmp_path / "memory"
    _note_id, repo_id = _create_synthetic_card(
        memory_api, memory_root=memory_root, repo_path=repo, project="proj-b", secret_marker="BUDGET_MARKER"
    )
    home = tmp_path / "llmd-home"
    bridge = _StaticWorkflowBridge("Mandatory workflow prompt.")
    disp, slot_id, launch_id, env_id = _setup_slot_and_launch(home, cwd=repo, workflow_bridge=bridge)
    principal = disp.project_card_principal(slot_id=slot_id, provider="codex")

    # 1. Shared preview preparation NEVER retrieves cards
    preview = disp.preview_new_session_workflow(
        slot_id=slot_id, provider="codex", environment_id=env_id, workflow_selection="standard", effective_cwd=str(repo)
    )
    assert "BUDGET_MARKER" not in json.dumps(preview)
    assert disp._project_card_events_for_launch(launch_id) == []

    # 2. Budget exhaustion omits advisory without weakening existing delivery_prompt
    disp.assign_slot_project(slot_id=slot_id, project="proj-b", canonical_repo_path=repo, apply=True)
    tight_policy = HostProjectCardPolicy(
        policy_id="pol-tight",
        memory_root=memory_root,
        grants=(
            HostProjectCardGrant(
                project="proj-b", providers=("codex",), principals=(principal,), repository_ids=(repo_id,)
            ),
        ),
        total_delivered_context_budget_chars=512,
        per_call_card_chars=512,
        session_card_budget_chars=512,
    )
    disp.project_card_policy = tight_policy
    budget_res = disp.prepare_execution_project_card_advisory(
        slot_id=slot_id,
        launch_id=launch_id,
        provider="codex",
        environment_id=env_id,
        repo_path=repo,
        existing_delivery_prompt="Mandatory workflow prompt.",
    )
    assert not budget_res.applied
    assert budget_res.status == "budget_exhausted"
    assert budget_res.delivery_prompt == "Mandatory workflow prompt."
    assert "BUDGET_MARKER" not in budget_res.delivery_prompt

    # 3. Optional retrieval failure omits advisory without weakening mandatory prompt
    disp.mark_launch_failed(launch_id=launch_id, detail="reset", apply=True)
    launch2 = disp.begin_launch(
        gui="P3D-GUI", name="worker-1", provider="codex", environment_selector=env_id, cwd=str(repo), apply=True
    )["details"]["launch_id"]
    disp.project_card_policy = HostProjectCardPolicy(
        policy_id="pol-ok",
        memory_root=memory_root,
        grants=(
            HostProjectCardGrant(
                project="proj-b", providers=("codex",), principals=(principal,), repository_ids=(repo_id,)
            ),
        ),
    )

    def _boom(*_args, **_kwargs):
        raise OSError("synthetic store read failure")

    monkeypatch.setattr("agent_memory.project_card.ProjectCardSession.read", _boom)
    err_res = disp.prepare_execution_project_card_advisory(
        slot_id=slot_id,
        launch_id=launch2,
        provider="codex",
        environment_id=env_id,
        repo_path=repo,
        existing_delivery_prompt="Mandatory workflow prompt.",
    )
    assert not err_res.applied
    assert err_res.status == "unavailable"
    assert err_res.delivery_prompt == "Mandatory workflow prompt."

    # 4. CLI dry-run preview does not retrieve project cards
    monkeypatch.setenv("PATH", f"{fake_provider_bin}{os.pathsep}{os.environ.get('PATH', '')}")
    disp.mark_launch_failed(launch_id=launch2, detail="done", apply=True)
    rc = dispatcher_cli_main(
        ["-H", str(home), "-j", "start", "-g", "P3D-GUI", "-n", "worker-1", "-p", "codex", "-C", str(repo), "-N", "-d"]
    )
    captured = capsys.readouterr()
    out = captured.out
    assert rc == 0, (out, captured.err)
    assert "BUDGET_MARKER" not in out


def test_cli_execution_composes_delivery_prompt_and_respects_mandatory_validation_gate(
    tmp_path: Path, memory_api: dict[str, Any], monkeypatch: pytest.MonkeyPatch, fake_provider_bin
) -> None:
    repo = _init_git_repo(tmp_path / "repo-cli")
    memory_root = tmp_path / "memory"
    marker = "CLI_EXEC_CARD_MARKER"
    _note_id, repo_id = _create_synthetic_card(
        memory_api, memory_root=memory_root, repo_path=repo, project="proj-cli", secret_marker=marker
    )
    home = tmp_path / "llmd-home"
    bridge = _StaticWorkflowBridge("Mandatory workflow prompt.")
    disp = DispatcherService(home_dir=home, workflow_bridge=bridge)
    disp.create_gui("CLI-GUI", apply=True)
    disp.create_slot(gui="CLI-GUI", name="worker-1", apply=True)
    slot_id = disp.get_slot(gui="CLI-GUI", name="worker-1")["slot_id"]
    principal = disp.project_card_principal(slot_id=slot_id, provider="codex")
    policy = HostProjectCardPolicy(
        policy_id="pol-cli",
        memory_root=memory_root,
        grants=(
            HostProjectCardGrant(
                project="proj-cli", providers=("codex",), principals=(principal,), repository_ids=(repo_id,)
            ),
        ),
    )
    disp.assign_slot_project(slot_id=slot_id, project="proj-cli", canonical_repo_path=repo, apply=True)

    # Mandatory validation failure must fail BEFORE any P3D reservation/retrieval
    missing_file = tmp_path / "does-not-exist.md"
    rc_fail = dispatcher_cli_main(
        [
            "-H", str(home), "start", "-g", "CLI-GUI", "-n", "worker-1", "-p", "codex",
            "-C", str(repo), "-I", str(missing_file), "--apply",
        ]
    )
    assert rc_fail != 0
    assert disp._rows(
        "SELECT 1 FROM activity_events WHERE payload_json LIKE '%p3d_card_disclosure_%'"
    ) == []

    # Execution with valid mandatory workflow_prep composes framed advisory card into bootstrap prompt
    captured_argvs: list[list[str]] = []

    class _FakeCompleted:
        returncode = 0
        stdout = (
            '{"type":"thread.started","thread_id":"codex-native-999"}\n'
            '{"type":"turn.completed"}\n'
        )
        stderr = ""

    def _fake_bootstrap(argv, **_kwargs):
        captured_argvs.append(list(argv))
        return _FakeCompleted()

    class _FakeProc:
        returncode = 0

    class _PolicyDispatcher(DispatcherService):
        def __init__(self, *a, **kw):
            kw.setdefault("project_card_policy", policy)
            kw.setdefault("workflow_bridge", bridge)
            super().__init__(*a, **kw)

    monkeypatch.setenv("PATH", f"{fake_provider_bin}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setattr("agent_continuity.dispatcher_cli._run_provider_with_progress", _fake_bootstrap)
    monkeypatch.setattr("agent_continuity.dispatcher_cli._run_provider_process", lambda *_a, **_kw: _FakeProc())
    monkeypatch.setattr("agent_continuity.dispatcher_cli._run_post_exit_menu", lambda *_a, **_kw: 0)
    monkeypatch.setattr("agent_continuity.dispatcher_cli.DispatcherService", _PolicyDispatcher)

    rc = dispatcher_cli_main(
        [
            "-H", str(home), "start", "-g", "CLI-GUI", "-n", "worker-1", "-p", "codex",
            "-C", str(repo), "-W", "standard", "-N", "--apply",
        ]
    )
    assert rc == 0
    assert len(captured_argvs) == 1
    prompt_arg = captured_argvs[0][-1]
    assert "Mandatory workflow prompt." in prompt_arg
    assert "[advisory-project-card " in prompt_arg
    assert marker in prompt_arg

    # Registry events must NOT contain the card body, and must distinguish host reservation from native ID
    events = disp._rows("SELECT payload_json FROM activity_events")
    assert all(marker not in row["payload_json"] for row in events)
    p3d_events = [
        json.loads(row["payload_json"])
        for row in events
        if "p3d_card_disclosure_" in row["payload_json"]
    ]
    outcomes = [e["outcome"] for e in p3d_events]
    assert "p3d_card_disclosure_reserved" in outcomes
    assert "p3d_card_disclosure_prepared" in outcomes
    assert "p3d_card_disclosure_submitted" in outcomes
    assert "p3d_card_disclosure_confirmed" in outcomes
    confirmed = [e for e in p3d_events if e["outcome"] == "p3d_card_disclosure_confirmed"][-1]
    assert confirmed["host_reservation_id"] != "codex-native-999"
    assert confirmed["confirmed_native_session_id"] == "codex-native-999"


def test_reauth_and_submission_reject_policy_replacement_repo_reassignment_and_revocation(
    tmp_path: Path, memory_api: dict[str, Any]
) -> None:
    repo_a = _init_git_repo(tmp_path / "repo-a")
    repo_b = _init_git_repo(tmp_path / "repo-b")
    memory_root = tmp_path / "memory"
    marker = "REAUTH_SECRET_MARKER"
    _note_a, repo_a_id = _create_synthetic_card(
        memory_api, memory_root=memory_root, repo_path=repo_a, project="proj-reauth", secret_marker=marker
    )
    _note_b, repo_b_id = _create_synthetic_card(
        memory_api, memory_root=memory_root, repo_path=repo_b, project="proj-reauth", secret_marker=marker
    )

    home = tmp_path / "llmd-home"
    disp, slot_id, launch1, env_id = _setup_slot_and_launch(home, provider="codex", cwd=repo_a)
    principal = disp.project_card_principal(slot_id=slot_id, provider="codex")
    policy_1 = HostProjectCardPolicy(
        policy_id="pol-1",
        memory_root=memory_root,
        grants=(
            HostProjectCardGrant(
                project="proj-reauth",
                providers=("codex",),
                principals=(principal,),
                repository_ids=(repo_a_id, repo_b_id),
                worktree_paths=(str(repo_a), str(repo_b)),
            ),
        ),
    )
    policy_2 = HostProjectCardPolicy(
        policy_id="pol-2",
        memory_root=memory_root,
        grants=policy_1.grants,
    )
    disp.project_card_policy = policy_1
    disp.assign_slot_project(slot_id=slot_id, project="proj-reauth", canonical_repo_path=repo_a, apply=True)

    # 1. Policy replacement during read fails reauthorization (does not reuse stale active_policy)
    res_pol = disp.prepare_execution_project_card_advisory(
        slot_id=slot_id,
        launch_id=launch1,
        provider="codex",
        environment_id=env_id,
        repo_path=repo_a,
        session_hook=lambda _s: setattr(disp, "project_card_policy", policy_2),
    )
    assert not res_pol.applied
    assert res_pol.status == "revoked"
    assert "policy_replaced" in res_pol.reason_codes
    assert marker not in (res_pol.delivery_prompt or "")

    # 2. Same-project repository reassignment during read fails reauthorization
    disp.mark_launch_failed(launch_id=launch1, detail="reset", apply=True)
    launch2 = disp.begin_launch(
        gui="P3D-GUI", name="worker-1", provider="codex", environment_selector=env_id, cwd=str(repo_a), apply=True
    )["details"]["launch_id"]
    disp.project_card_policy = policy_1
    res_repo = disp.prepare_execution_project_card_advisory(
        slot_id=slot_id,
        launch_id=launch2,
        provider="codex",
        environment_id=env_id,
        repo_path=repo_a,
        session_hook=lambda _s: disp.assign_slot_project(
            slot_id=slot_id, project="proj-reauth", canonical_repo_path=repo_b, apply=True
        ),
    )
    assert not res_repo.applied
    assert res_repo.status == "revoked"
    assert "worktree_binding_changed" in res_repo.reason_codes
    assert marker not in (res_repo.delivery_prompt or "")

    # 3. Authoritative final submission boundary rejects revocation between prepare and submit
    disp.mark_launch_failed(launch_id=launch2, detail="reset", apply=True)
    disp.assign_slot_project(slot_id=slot_id, project="proj-reauth", canonical_repo_path=repo_a, apply=True)
    launch3 = disp.begin_launch(
        gui="P3D-GUI", name="worker-1", provider="codex", environment_selector=env_id, cwd=str(repo_a), apply=True
    )["details"]["launch_id"]
    prepared = disp.prepare_execution_project_card_advisory(
        slot_id=slot_id,
        launch_id=launch3,
        provider="codex",
        environment_id=env_id,
        repo_path=repo_a,
    )
    assert prepared.applied is True

    # Revoke policy right before submission
    disp.project_card_policy = None
    submitted_denied = disp.mark_project_card_submitted(
        slot_id=slot_id,
        launch_id=launch3,
        provider="codex",
        environment_id=env_id,
        advisory_result=prepared,
        repo_path=repo_a,
    )
    assert submitted_denied is False
    events3 = disp._project_card_events_for_launch(launch3)
    assert events3[-1]["payload"]["outcome"] == "p3d_card_disclosure_omitted"
    assert events3[-1]["payload"]["status"] == "revoked"
    assert all(ev["payload"]["outcome"] != "p3d_card_disclosure_submitted" for ev in events3)

    # 4. Valid submission succeeds once and blocks replay
    disp.mark_launch_failed(launch_id=launch3, detail="reset", apply=True)
    disp.project_card_policy = policy_1
    launch4 = disp.begin_launch(
        gui="P3D-GUI", name="worker-1", provider="codex", environment_selector=env_id, cwd=str(repo_a), apply=True
    )["details"]["launch_id"]
    prepared4 = disp.prepare_execution_project_card_advisory(
        slot_id=slot_id,
        launch_id=launch4,
        provider="codex",
        environment_id=env_id,
        repo_path=repo_a,
    )
    assert prepared4.applied is True
    assert disp.mark_project_card_submitted(
        slot_id=slot_id,
        launch_id=launch4,
        provider="codex",
        environment_id=env_id,
        advisory_result=prepared4,
        repo_path=repo_a,
    ) is True
    assert disp.mark_project_card_submitted(
        slot_id=slot_id,
        launch_id=launch4,
        provider="codex",
        environment_id=env_id,
        advisory_result=prepared4,
        repo_path=repo_a,
    ) is False


def test_cli_agy_native_allocation_omits_card_and_codex_native_alloc_accounts_submission(
    tmp_path: Path,
    memory_api: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    fake_provider_bin,
) -> None:
    from agent_continuity.native_bootstrap import NativeAllocationStatus, NativeSessionAllocation

    repo = _init_git_repo(tmp_path / "repo-native")
    memory_root = tmp_path / "memory"
    marker = "NATIVE_ALLOC_CARD_MARKER"
    _note_id, repo_id = _create_synthetic_card(
        memory_api, memory_root=memory_root, repo_path=repo, project="proj-native", secret_marker=marker
    )
    home = tmp_path / "llmd-home"
    bridge = _StaticWorkflowBridge("Mandatory workflow prompt.")
    disp = DispatcherService(home_dir=home, workflow_bridge=bridge)
    disp.create_gui("NAT-GUI", apply=True)
    disp.create_slot(gui="NAT-GUI", name="agy-worker", apply=True)
    disp.create_slot(gui="NAT-GUI", name="codex-worker", apply=True)
    agy_slot_id = disp.get_slot(gui="NAT-GUI", name="agy-worker")["slot_id"]
    codex_slot_id = disp.get_slot(gui="NAT-GUI", name="codex-worker")["slot_id"]

    policy = HostProjectCardPolicy(
        policy_id="pol-native",
        memory_root=memory_root,
        grants=(
            HostProjectCardGrant(
                project="proj-native",
                providers=("codex", "agy"),
                principals=(
                    disp.project_card_principal(slot_id=agy_slot_id, provider="agy"),
                    disp.project_card_principal(slot_id=codex_slot_id, provider="codex"),
                ),
                repository_ids=(repo_id,),
            ),
        ),
    )
    disp.assign_slot_project(slot_id=agy_slot_id, project="proj-native", canonical_repo_path=repo, apply=True)
    disp.assign_slot_project(slot_id=codex_slot_id, project="proj-native", canonical_repo_path=repo, apply=True)

    class _PolicyDispatcher(DispatcherService):
        def __init__(self, *a, **kw):
            kw.setdefault("project_card_policy", policy)
            kw.setdefault("workflow_bridge", bridge)
            super().__init__(*a, **kw)

    monkeypatch.setenv("PATH", f"{fake_provider_bin}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setattr("agent_continuity.dispatcher_cli.DispatcherService", _PolicyDispatcher)
    monkeypatch.setattr("agent_continuity.dispatcher_cli._native_allocation_qualification", lambda p: {"provider": p, "qualified": True})
    monkeypatch.setattr("agent_continuity.dispatcher_cli._run_post_exit_menu", lambda *_a, **_kw: 0)

    # 1. AGY native allocation rejects prompt delivery: optional P3D card is omitted without breaking launch
    def _fake_alloc_agy(req):
        return NativeSessionAllocation(
            provider="agy",
            status=NativeAllocationStatus.ALLOCATED,
            native_session_id="agy-native-111",
            persisted=True,
            interactively_resumable=True,
            persistence_evidence={"source": "synthetic"},
        )

    def _fake_reserved_proc_agy(_disp, _argv, **_kw):
        on_start = _kw.get("on_provider_startup")
        if on_start:
            on_start(4242)

        class _Proc:
            returncode = 0

        return _Proc()

    monkeypatch.setattr("agent_continuity.native_bootstrap.allocate_native_session", _fake_alloc_agy)
    monkeypatch.setattr("agent_continuity.dispatcher_cli._run_reserved_provider_process", _fake_reserved_proc_agy)

    rc_agy = dispatcher_cli_main(
        ["-H", str(home), "start", "-g", "NAT-GUI", "-n", "agy-worker", "-p", "agy", "-C", str(repo), "-N", "--apply"]
    )
    assert rc_agy == 0
    assert disp._rows(
        "SELECT 1 FROM activity_events WHERE payload_json LIKE '%p3d_card_disclosure_%'"
    ) == []

    # 2. Codex native allocation delivers advisory prompt and accounts submission + confirmation
    observed_prompts: list[str | None] = []

    def _fake_alloc_codex(req):
        return NativeSessionAllocation(
            provider="codex",
            status=NativeAllocationStatus.ALLOCATED,
            native_session_id="codex-native-222",
            persisted=True,
            interactively_resumable=True,
            persistence_evidence={"source": "synthetic"},
        )

    def _fake_reserved_proc_codex(_disp, argv, **_kw):
        observed_prompts.append(argv[-1] if argv else None)
        on_start = _kw.get("on_provider_startup")
        if on_start:
            on_start(4343)

        class _Proc:
            returncode = 0

        return _Proc()

    monkeypatch.setattr("agent_continuity.native_bootstrap.allocate_native_session", _fake_alloc_codex)
    monkeypatch.setattr("agent_continuity.dispatcher_cli._run_reserved_provider_process", _fake_reserved_proc_codex)

    rc_codex = dispatcher_cli_main(
        [
            "-H", str(home), "start", "-g", "NAT-GUI", "-n", "codex-worker", "-p", "codex",
            "-C", str(repo), "-W", "standard", "-N", "--apply",
        ]
    )
    capsys.readouterr()
    assert rc_codex == 0
    assert len(observed_prompts) == 1
    assert observed_prompts[0] is not None
    assert "Mandatory workflow prompt." in observed_prompts[0]
    assert marker in observed_prompts[0]

    events = disp._rows("SELECT payload_json FROM activity_events")
    assert all(marker not in row["payload_json"] for row in events)
    p3d_events = [
        json.loads(row["payload_json"])
        for row in events
        if "p3d_card_disclosure_" in row["payload_json"]
    ]
    outcomes = [e["outcome"] for e in p3d_events]
    assert outcomes == [
        "p3d_card_disclosure_reserved",
        "p3d_card_disclosure_prepared",
        "p3d_card_disclosure_submitted",
        "p3d_card_disclosure_confirmed",
    ]
    assert p3d_events[-1]["confirmed_native_session_id"] == "codex-native-222"


def test_narrowed_grants_with_same_policy_id_and_exact_prepared_binding(
    tmp_path: Path, memory_api: dict[str, Any]
) -> None:
    repo_a = _init_git_repo(tmp_path / "repo-a")
    repo_b = _init_git_repo(tmp_path / "repo-b")
    memory_root = tmp_path / "memory"
    marker = "EXACT_BINDING_MARKER"
    _note_a, repo_a_id = _create_synthetic_card(
        memory_api, memory_root=memory_root, repo_path=repo_a, project="proj-exact", secret_marker=marker
    )
    _note_b, repo_b_id = _create_synthetic_card(
        memory_api, memory_root=memory_root, repo_path=repo_b, project="proj-exact", secret_marker=marker
    )

    home = tmp_path / "llmd-home"
    disp, slot_id, launch1, env_id = _setup_slot_and_launch(home, provider="codex", cwd=repo_a)
    principal = disp.project_card_principal(slot_id=slot_id, provider="codex")
    broad_policy = HostProjectCardPolicy(
        policy_id="pol-same-id",
        memory_root=memory_root,
        grants=(
            HostProjectCardGrant(
                project="proj-exact",
                providers=("codex",),
                principals=(principal,),
                repository_ids=(repo_a_id, repo_b_id),
                worktree_paths=(str(repo_a), str(repo_b)),
            ),
        ),
    )
    # Same policy_id, but repository_ids narrowed (still includes repo_a_id)
    narrowed_policy = HostProjectCardPolicy(
        policy_id="pol-same-id",
        memory_root=memory_root,
        grants=(
            HostProjectCardGrant(
                project="proj-exact",
                providers=("codex",),
                principals=(principal,),
                repository_ids=(repo_a_id,),
                worktree_paths=(str(repo_a),),
            ),
        ),
    )
    assert broad_policy.policy_id == narrowed_policy.policy_id
    assert broad_policy.policy_digest != narrowed_policy.policy_digest

    disp.project_card_policy = broad_policy
    disp.assign_slot_project(slot_id=slot_id, project="proj-exact", canonical_repo_path=repo_a, apply=True)

    # 1. Narrowing repository grants during retrieval with identical policy_id fails reauthorization
    res_narrow_reauth = disp.prepare_execution_project_card_advisory(
        slot_id=slot_id,
        launch_id=launch1,
        provider="codex",
        environment_id=env_id,
        repo_path=repo_a,
        session_hook=lambda _s: setattr(disp, "project_card_policy", narrowed_policy),
    )
    assert not res_narrow_reauth.applied
    assert res_narrow_reauth.status == "revoked"
    assert "policy_grant_changed" in res_narrow_reauth.reason_codes
    assert marker not in (res_narrow_reauth.delivery_prompt or "")

    # 2. Narrowing repository grants between prepare and submit with identical policy_id fails submission
    disp.mark_launch_failed(launch_id=launch1, detail="reset", apply=True)
    disp.project_card_policy = broad_policy
    launch2 = disp.begin_launch(
        gui="P3D-GUI", name="worker-1", provider="codex", environment_selector=env_id, cwd=str(repo_a), apply=True
    )["details"]["launch_id"]
    prepared2 = disp.prepare_execution_project_card_advisory(
        slot_id=slot_id,
        launch_id=launch2,
        provider="codex",
        environment_id=env_id,
        repo_path=repo_a,
    )
    assert prepared2.applied is True
    assert prepared2.grant_digest is not None
    assert prepared2.policy_digest == broad_policy.policy_digest

    disp.project_card_policy = narrowed_policy
    assert disp.mark_project_card_submitted(
        slot_id=slot_id,
        launch_id=launch2,
        provider="codex",
        environment_id=env_id,
        advisory_result=prepared2,
        repo_path=repo_a,
    ) is False
    events2 = disp._project_card_events_for_launch(launch2)
    assert events2[-1]["payload"]["outcome"] == "p3d_card_disclosure_omitted"
    assert "policy_grant_changed" in events2[-1]["payload"]["reason_codes"]

    # 3. Missing preparation is rejected at submission
    disp.mark_launch_failed(launch_id=launch2, detail="reset", apply=True)
    disp.project_card_policy = broad_policy
    launch3 = disp.begin_launch(
        gui="P3D-GUI", name="worker-1", provider="codex", environment_selector=env_id, cwd=str(repo_a), apply=True
    )["details"]["launch_id"]
    assert disp.mark_project_card_submitted(
        slot_id=slot_id,
        launch_id=launch3,
        provider="codex",
        environment_id=env_id,
        repo_path=repo_a,
    ) is False
    events3 = disp._project_card_events_for_launch(launch3)
    assert events3[-1]["payload"]["outcome"] == "p3d_card_disclosure_omitted"
    assert "prepared_disclosure_missing" in events3[-1]["payload"]["reason_codes"]

    # 4. Cross-launch substitution is rejected even when target launch has its own prepared disclosure
    disp.mark_launch_failed(launch_id=launch3, detail="reset", apply=True)
    launch4 = disp.begin_launch(
        gui="P3D-GUI", name="worker-1", provider="codex", environment_selector=env_id, cwd=str(repo_a), apply=True
    )["details"]["launch_id"]
    prepared4 = disp.prepare_execution_project_card_advisory(
        slot_id=slot_id,
        launch_id=launch4,
        provider="codex",
        environment_id=env_id,
        repo_path=repo_a,
    )
    assert prepared4.applied is True
    # Substitute prepared2 (from launch2) into launch4 submission
    assert disp.mark_project_card_submitted(
        slot_id=slot_id,
        launch_id=launch4,
        provider="codex",
        environment_id=env_id,
        advisory_result=prepared2,
        repo_path=repo_a,
    ) is False
    events4 = disp._project_card_events_for_launch(launch4)
    assert events4[-1]["payload"]["outcome"] == "p3d_card_disclosure_omitted"
    assert "prepared_disclosure_mismatch" in events4[-1]["payload"]["reason_codes"]
    # Consumed/omitted launch4 cannot subsequently be submitted even with prepared4
    assert disp.mark_project_card_submitted(
        slot_id=slot_id,
        launch_id=launch4,
        provider="codex",
        environment_id=env_id,
        advisory_result=prepared4,
        repo_path=repo_a,
    ) is False
