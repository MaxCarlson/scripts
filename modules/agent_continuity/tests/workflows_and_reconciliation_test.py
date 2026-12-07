from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from io import StringIO
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from agent_continuity.dispatcher import DispatcherService
from agent_continuity.dispatcher_cli import build_parser, dispatch
from agent_continuity.errors import ContinuityError
from agent_continuity.runtime_discovery import ManagementState, MatchStatus, ProcessLiveness
from agent_continuity.workflows import (
    LocalAgentBridgeWorkflowAdapter,
    ResourceStatus,
    discover_workflow_resources,
    prepare_additive_workflow_init,
    reconcile_activity_and_associations,
    resolve_authoritative_runtime_identity,
    validate_addressed_handoff,
)


def test_workflow_resource_snapshot_deduplicates_common_and_preserves_exact_text() -> None:
    common = "  Common policy starts here.\n\nKeep trailing whitespace. \n"
    handoff = "Handoff-only instructions.\n"
    common_digest = hashlib.sha256(common.encode("utf-8")).hexdigest()
    handoff_digest = hashlib.sha256(handoff.encode("utf-8")).hexdigest()
    def resource(resource_id: str, content: str, digest: str) -> ResourceStatus:
        return ResourceStatus(
            resource_id=resource_id, revision=digest[:12], digest=digest, provider="codex",
            runtime="windows", status="available", installed=True, callable=True,
            runtime_verified=False, content=content,
        )

    prepared = prepare_additive_workflow_init(
        provider="codex", runtime="windows", is_new_session=True, selection="handoff",
        resources=(resource("workflow.common", common, common_digest),
                   resource("workflow.common", common, common_digest),
                   resource("workflow.handoff", handoff, handoff_digest)),
    )

    assert prepared["delivery_prompt"].count("[workflow.common@") == 1
    assert f"[workflow.common@{common_digest[:12]}]\n{common}" in prepared["delivery_prompt"]
    assert f"[workflow.handoff@{handoff_digest[:12]}]\n{handoff}" in prepared["delivery_prompt"]
    assert [item["resource_id"] for item in prepared["provenance"]] == [
        "workflow.common", "workflow.handoff",
    ]
    assert prepared["resource_snapshot"]["schema_version"] == 2
    assert [item["id"] for item in prepared["resource_snapshot"]["resources"]] == [
        "workflow.common", "workflow.handoff",
    ]


def test_custom_instruction_files_keep_order_and_distinguish_same_basename_paths(tmp_path: Path) -> None:
    from agent_continuity.workflows import prepare_additive_workflow_init

    first_dir = tmp_path / "one"
    second_dir = tmp_path / "two"
    first_dir.mkdir()
    second_dir.mkdir()
    first = first_dir / "AGENTS.md"
    second = second_dir / "AGENTS.md"
    first.write_text("first instructions\n", encoding="utf-8")
    second.write_text("second instructions\n", encoding="utf-8")

    prepared = prepare_additive_workflow_init(
        provider="codex", runtime="windows", is_new_session=True, selection="hybrid",
        resources=(), custom_instruction_paths=(str(first), str(second)), effective_cwd=str(tmp_path),
    )

    snapshot = prepared["resource_snapshot"]
    assert snapshot["schema_version"] == 2
    assert [item["path"] for item in snapshot["resources"]] == [str(first.resolve()), str(second.resolve())]
    assert snapshot["resources"][0]["id"] != snapshot["resources"][1]["id"]
    assert prepared["delivery_prompt"].index("first instructions") < prepared["delivery_prompt"].index("second instructions")


def test_custom_instruction_paths_resolve_from_effective_cwd_and_fail_on_digest_change(tmp_path: Path) -> None:
    from agent_continuity.workflows import prepare_additive_workflow_init

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    instructions = workspace / "instructions.md"
    instructions.write_text("before\n", encoding="utf-8")
    unsupported = prepare_additive_workflow_init(
        provider="claude", runtime="windows", is_new_session=True, selection=None,
        resources=(), custom_instruction_paths=(str(instructions),), effective_cwd=str(workspace),
    )
    assert unsupported["status"] == "unsupported"
    assert unsupported["delivery_prompt"] is None
    prepared = prepare_additive_workflow_init(
        provider="codex", runtime="windows", is_new_session=True, selection=None,
        resources=(), custom_instruction_paths=("instructions.md",), effective_cwd=str(workspace),
    )
    entry = prepared["resource_snapshot"]["resources"][0]
    assert entry["path"] == str(instructions.resolve())

    instructions.write_text("after\n", encoding="utf-8")
    changed = prepare_additive_workflow_init(
        provider="codex", runtime="windows", is_new_session=True, selection=None,
        resources=(), custom_instruction_paths=("instructions.md",), effective_cwd=str(workspace),
        expected_digests={entry["id"]: entry["sha256"]},
    )
    assert changed["status"] == "degraded"
    assert changed["delivery_prompt"] is None
    assert [item["status"] for item in changed["limitations"]] == ["changed"]
    replaced = prepare_additive_workflow_init(
        provider="codex", runtime="windows", is_new_session=True, selection=None,
        resources=(), custom_instruction_paths=("instructions.md",), effective_cwd=str(workspace),
        expected_digests={entry["id"]: entry["sha256"]}, allow_replacement=True,
    )
    assert replaced["status"] == "ready"
    assert instructions.read_bytes().decode("utf-8") in replaced["delivery_prompt"]


@pytest.mark.parametrize("flag", ["-I", "--instructions-file", "--instruction-file"])
def test_instruction_file_cli_aliases_are_repeatable(flag: str) -> None:
    parser = build_parser()
    args = parser.parse_args([
        "start", "GUI", "Agent", "-p", "codex", flag, "first.md", flag, "second.md",
    ])
    assert args.instruction_files == ["first.md", "second.md"]


def test_conflicting_duplicate_resource_digests_are_excluded_but_other_resources_survive() -> None:
    def resource(resource_id: str, content: str) -> ResourceStatus:
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        return ResourceStatus(
            resource_id=resource_id, revision=digest[:12], digest=digest, provider="codex",
            runtime="windows", status="available", installed=True, callable=True,
            runtime_verified=False, content=content,
        )

    prepared = prepare_additive_workflow_init(
        provider="codex", runtime="windows", is_new_session=True, selection="hybrid",
        resources=(resource("workflow.common", "first common"),
                   resource("workflow.common", "conflicting common"),
                   resource("workflow.handoff", "handoff survives")),
    )

    assert prepared["status"] == "degraded"
    assert prepared["delivery_prompt"] is None
    assert prepared["limitations"] == [{
        "resource_id": "workflow.common",
        "status": "conflicting",
        "detail": "duplicate resource identity has different content digests",
    }]


def test_local_agent_bridge_adapter_consumes_schema_v1_bundle_without_claiming_runtime_load(
    monkeypatch,
) -> None:
    content = "\n exact resolver text \n"
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    payload = {
        "schema_version": 1,
        "selection": "hybrid",
        "resources": [
            {"id": "workflow.common", "path": "instructions/workflow-common.snippet.md",
             "sha256": digest, "content": content},
            {"id": "workflow.handoff", "path": "workflows/handoff.md",
             "sha256": digest, "content": content},
            {"id": "workflow.goal", "path": "workflows/goal.md",
             "sha256": digest, "content": content},
        ],
    }
    package = ModuleType("local_agent_bridge")
    package.__path__ = []
    resolver = ModuleType("local_agent_bridge.workflow_resources")
    resolver.resolve_workflow_resources = lambda selection: {**payload, "selection": selection}
    monkeypatch.setitem(sys.modules, "local_agent_bridge", package)
    monkeypatch.setitem(sys.modules, "local_agent_bridge.workflow_resources", resolver)

    items = LocalAgentBridgeWorkflowAdapter().list_resources("codex", "windows", selection="hybrid")

    assert len(items) == 3
    assert items[0]["schema_version"] == 1
    assert items[0]["content"] == content
    assert items[0]["digest"] == digest
    assert items[0]["supported"] is True
    assert items[0]["runtime_verified"] is False


def test_local_agent_bridge_adapter_uses_configured_interpreter_and_validates_exact_bundle(
    tmp_path: Path, monkeypatch,
) -> None:
    common = "common instructions\n"
    handoff = "handoff instructions\n"
    payload = {
        "schema_version": 1,
        "selection": "handoff",
        "resources": [
            {"id": "workflow.common", "path": "instructions/workflow-common.snippet.md",
             "sha256": hashlib.sha256(common.encode()).hexdigest(), "content": common},
            {"id": "workflow.handoff", "path": "workflows/handoff.md",
             "sha256": hashlib.sha256(handoff.encode()).hexdigest(), "content": handoff},
        ],
    }
    interpreter = tmp_path / "bridge-python.exe"
    interpreter.write_bytes(b"guarded resolver placeholder")
    monkeypatch.setenv("LLMD_WORKFLOW_BRIDGE_PYTHON", str(interpreter))
    invocations = []

    def resolve_with_bridge(argv, **kwargs):
        invocations.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(subprocess, "run", resolve_with_bridge)

    items = LocalAgentBridgeWorkflowAdapter().list_resources("agy", "windows", selection="handoff")

    assert [item["resource_id"] for item in items] == ["workflow.common", "workflow.handoff"]
    assert [item["path"] for item in items] == [
        "instructions/workflow-common.snippet.md", "workflows/handoff.md",
    ]
    assert [item["content"] for item in items] == [common, handoff]
    assert all(item["installed"] and item["callable"] and item["supported"] for item in items)
    argv, kwargs = invocations[0]
    assert argv == [str(interpreter.resolve()), "-I", "-m",
                    "local_agent_bridge.workflow_resources", "handoff", "--json"]
    assert kwargs["shell"] is False
    assert kwargs["check"] is False


def test_local_agent_bridge_adapter_uses_only_recognized_toolkit_launcher(monkeypatch, tmp_path: Path) -> None:
    toolkit = tmp_path / "toolkit"
    launcher_dir = toolkit / "bin"
    launcher_dir.mkdir(parents=True)
    interpreter = toolkit / ".venv" / "Scripts" / "python.exe"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_bytes(b"guarded resolver placeholder")
    (launcher_dir / "local_agent.cmd").write_text(
        '@rem llm-agent-toolkit-managed-launcher-v1\n'
        'set "ROOT=%~dp0.."\n'
        '"%ROOT%\\.venv\\Scripts\\python.exe" -I -m toolkit_cli.dispatch %*\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("PATH", str(launcher_dir))
    monkeypatch.delenv("LLMD_WORKFLOW_BRIDGE_PYTHON", raising=False)
    # Force the import-unavailable resolver branch even when the host has the
    # bridge installed; this test is specifically about recognized launcher
    # fallback, not the importable-bridge precedence covered above.
    import sys
    monkeypatch.setitem(sys.modules, "local_agent_bridge", None)
    monkeypatch.setitem(sys.modules, "local_agent_bridge.workflow_resources", None)
    payload = {
        "schema_version": 1,
        "selection": "standard",
        "resources": [{
            "id": "workflow.common", "path": "instructions/workflow-common.snippet.md",
            "sha256": hashlib.sha256(b"common").hexdigest(), "content": "common",
        }],
    }
    invocation = []

    def resolve_with_bridge(argv, **kwargs):
        invocation.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(subprocess, "run", resolve_with_bridge)
    items = LocalAgentBridgeWorkflowAdapter().list_resources("codex", "windows")

    assert items[0]["resolver_interpreter"] == str(interpreter.resolve())
    assert invocation[0][0][0] == str(interpreter.resolve())
    assert invocation[0][1]["shell"] is False


def test_local_agent_bridge_adapter_rejects_partial_or_reordered_workflow_bundle(monkeypatch) -> None:
    content = "common only\n"
    digest = hashlib.sha256(content.encode()).hexdigest()
    payload = {
        "schema_version": 1,
        "selection": "handoff",
        "resources": [{"id": "workflow.common", "path": "instructions/workflow-common.snippet.md",
                       "sha256": digest, "content": content}],
    }
    package = ModuleType("local_agent_bridge")
    package.__path__ = []
    resolver = ModuleType("local_agent_bridge.workflow_resources")
    resolver.resolve_workflow_resources = lambda _selection: payload
    monkeypatch.setitem(sys.modules, "local_agent_bridge", package)
    monkeypatch.setitem(sys.modules, "local_agent_bridge.workflow_resources", resolver)
    monkeypatch.delenv("LLMD_WORKFLOW_BRIDGE_PYTHON", raising=False)

    with pytest.raises(ValueError, match="workflow.handoff"):
        LocalAgentBridgeWorkflowAdapter().list_resources("codex", "windows", selection="handoff")


def test_workflow_discovery_errors_do_not_echo_instruction_text() -> None:
    secret_text = "private instruction body must not appear in diagnostics"

    def fail_with_content(*_args, **_kwargs):
        raise RuntimeError(secret_text)

    resources = discover_workflow_resources(
        SimpleNamespace(list_resources=fail_with_content),
        provider="codex", runtime="windows", selection="handoff",
    )

    assert [item.resource_id for item in resources] == ["workflow.common", "workflow.handoff"]
    assert all(item.status == "unavailable" for item in resources)
    assert secret_text not in " ".join(item.detail or "" for item in resources)


def test_start_preview_reports_unavailable_workflow_resources_and_apply_does_not_reserve(
    tmp_path: Path, monkeypatch,
) -> None:
    class MissingBridge:
        def list_resources(self, *_args, **_kwargs):
            raise ModuleNotFoundError("No module named 'local_agent_bridge'")

    monkeypatch.setattr("agent_continuity.workflows.LocalAgentBridgeWorkflowAdapter", MissingBridge)
    monkeypatch.setattr(
        "agent_continuity.dispatcher_cli._new_launch_preview",
        lambda _dispatcher, _provider, environment_id, cwd, _args, **_kwargs: {
            "cwd": str(cwd or tmp_path),
            "environment": {"id": environment_id, "runtime_kind": "windows"},
        },
    )
    created = []
    original_init = DispatcherService.__init__

    def capture_dispatcher(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        created.append(self)

    monkeypatch.setattr(DispatcherService, "__init__", capture_dispatcher)
    original_prepare_start = DispatcherService.prepare_start

    def reject_applying_prepare_start(self, *args, **kwargs):
        if kwargs.get("apply"):
            pytest.fail("unavailable instructions must be rejected before reservation")
        return original_prepare_start(self, *args, **kwargs)

    monkeypatch.setattr(
        DispatcherService, "prepare_start",
        reject_applying_prepare_start,
    )
    parser = build_parser()
    preview_output = StringIO()
    preview_code = dispatch(
        parser.parse_args(["-H", str(tmp_path / "registry"), "start", "GUI", "Agent",
                           "-p", "codex", "-W", "handoff", "-d", "-j"]),
        parser, input_stream=StringIO(), output_stream=preview_output,
    )
    preview = json.loads(preview_output.getvalue())["launch_preview"]["session_instructions"]

    assert preview_code == 0
    assert preview["status"] == "unavailable"
    assert [(item["id"], item["status"]) for item in preview["workflow_resources"]] == [
        ("workflow.common", "unavailable"), ("workflow.handoff", "unavailable"),
    ]
    assert "local_agent_bridge" in " ".join(preview["limitations"])
    assert "common instructions" not in preview_output.getvalue()
    assert created[-1].list_pending_launches() == []

    apply_output = StringIO()
    with pytest.raises(ContinuityError) as raised:
        dispatch(
            parser.parse_args(["-H", str(tmp_path / "apply-registry"), "start", "GUI", "Agent",
                               "-p", "codex", "-W", "handoff", "-a"]),
            parser, input_stream=StringIO(), output_stream=apply_output,
        )
    assert "workflow.common" in str(raised.value)
    assert "workflow.handoff" in str(raised.value)
    assert "no launch reservation" in str(raised.value)
    assert created[-1].list_pending_launches() == []


def test_switch_dry_run_reports_unavailable_inherited_workflow(tmp_path: Path, monkeypatch) -> None:
    class MissingBridge:
        def list_resources(self, *_args, **_kwargs):
            raise ModuleNotFoundError("No module named 'local_agent_bridge'")

    monkeypatch.setattr("agent_continuity.workflows.LocalAgentBridgeWorkflowAdapter", MissingBridge)
    monkeypatch.setattr(
        "agent_continuity.dispatcher_cli._new_launch_preview",
        lambda _dispatcher, _provider, environment_id, cwd, _args, **_kwargs: {
            "cwd": str(cwd or tmp_path),
            "environment": {"id": environment_id, "runtime_kind": "windows"},
        },
    )
    home = tmp_path / "switch-registry"
    dispatcher = DispatcherService(home_dir=home)
    dispatcher.create_gui("GUI", apply=True)
    dispatcher.create_slot(gui="GUI", name="Agent", apply=True)
    dispatcher.set_workflow_type(gui="GUI", agent="Agent", workflow_type="handoff", apply=True)

    parser = build_parser()
    output = StringIO()
    result = dispatch(
        parser.parse_args(["-H", str(home), "switch", "-g", "GUI", "-n", "Agent",
                           "-p", "agy", "-d", "-j"]),
        parser, input_stream=StringIO(), output_stream=output,
    )

    preview = json.loads(output.getvalue())["launch_preview"]["session_instructions"]
    assert result == 0
    assert preview["status"] == "unavailable"
    assert [item["id"] for item in preview["workflow_resources"]] == [
        "workflow.common", "workflow.handoff",
    ]


def test_workflow_preview_uses_runtime_from_launch_preview_without_persisted_environment(tmp_path: Path) -> None:
    dispatcher = DispatcherService(home_dir=tmp_path / "runtime-preview-registry")
    observed = []
    digest = hashlib.sha256(b"common").hexdigest()
    bridge = SimpleNamespace(
        list_resources=lambda _provider, runtime, *, selection="standard": observed.append(
            (runtime, selection)
        ) or [{
            "resource_id": "workflow.common", "revision": digest[:12], "digest": digest,
            "content": "common", "installed": True, "callable": True,
            "runtime_verified": False, "supported": runtime == "windows",
        }],
    )

    prepared = dispatcher.preview_new_session_workflow(
        provider="codex", environment_id="local", runtime_kind="windows",
        bridge=bridge, workflow_selection="standard", effective_cwd=str(tmp_path),
    )

    assert observed == [("windows", "standard")]
    assert prepared["status"] == "ready"
    assert prepared["delivery_prompt"] is not None


def test_llmd_list_orders_groups_and_agents_by_actual_activity_and_empty_last(tmp_path: Path) -> None:
    home = tmp_path / "registry"
    d = DispatcherService(home_dir=home)
    d.create_gui("EmptyGUI", apply=True)
    d.create_gui("OlderGUI", apply=True)
    d.create_slot(gui="OlderGUI", name="OldAgent", apply=True)
    d.attach_session(gui="OlderGUI", name="OldAgent", provider="codex", session_id="s-old", apply=True)
    d.create_gui("NewerGUI", apply=True)
    d.create_slot(gui="NewerGUI", name="FirstAgent", apply=True)
    d.attach_session(gui="NewerGUI", name="FirstAgent", provider="codex", session_id="s-1", apply=True)
    d.create_slot(gui="NewerGUI", name="LatestAgent", apply=True)
    d.attach_session(gui="NewerGUI", name="LatestAgent", provider="agy", session_id="s-2", apply=True)

    parser = build_parser()
    j_out = StringIO()
    assert dispatch(parser.parse_args(["-H", str(home), "list", "-j"]), parser,
                    input_stream=StringIO(), output_stream=j_out) == 0
    doc = json.loads(j_out.getvalue())
    assert [c["alias"] for c in doc["conversations"]] == ["NewerGUI", "OlderGUI", "EmptyGUI"]
    assert [s["name"] for s in doc["conversations"][0]["slots"]] == ["LatestAgent", "FirstAgent"]

    t_out = StringIO()
    assert dispatch(parser.parse_args(["-H", str(home), "list", "-c", "never"]), parser,
                    input_stream=StringIO(), output_stream=t_out) == 0
    text = t_out.getvalue()
    assert text.index("NewerGUI") < text.index("OlderGUI") < text.index("EmptyGUI")
    assert text.index("LatestAgent") < text.index("FirstAgent")


def test_managed_restoration_contracts_and_fail_closed_guards(tmp_path: Path) -> None:
    home = tmp_path / "registry"
    d = DispatcherService(home_dir=home)
    d.create_gui("G", apply=True)
    d.create_slot(gui="G", name="A", apply=True)
    d.attach_session(gui="G", name="A", provider="codex", session_id="s-1", apply=True)
    slot = d.get_slot(gui="G", name="A")
    assert d.slot_lock_path(slot["slot_id"]) == home / f"slot-{slot['slot_id']}.lock"

    env_id = slot["current"]["environment_id"]
    for stage in ("relay_spawned", "dispatcher_accepted", "provider_associated"):
        res = d.accept_managed_restoration(
            slot_id=slot["slot_id"], provider="codex", environment_id=env_id, session_id="s-1", stage=stage
        )
        assert res["stage"] == stage

    with pytest.raises(ContinuityError, match="stale or ambiguous"):
        d.accept_managed_restoration(
            slot_id=slot["slot_id"], provider="codex", environment_id=env_id, session_id="wrong", stage="dispatcher_accepted"
        )

    d.begin_launch(gui="G", name="A", provider="claude", apply=True)
    with pytest.raises(ContinuityError, match="pending launch"):
        d.accept_managed_restoration(
            slot_id=slot["slot_id"], provider="codex", environment_id=env_id, session_id="s-1", stage="dispatcher_accepted"
        )


def test_llmd_50_to_54_workflow_identity_handoff_and_reconciliation() -> None:
    bridge = SimpleNamespace(
        list_resources=lambda _p, _r, *, selection="standard": [
            {"resource_id": "wf.review", "revision": "1", "digest": "2c26b46b68ffc68ff99b453c1d30413413422d706483bfa0f98a5e886266e7ae", "content": "foo", "installed": True, "callable": True, "runtime_verified": True},
            {"resource_id": "wf.missing", "revision": "1", "digest": "def", "installed": False, "callable": False},
        ],
        read_resource=lambda _rid, _rev=None, *, selection="standard": None,
    )
    resources = discover_workflow_resources(bridge, provider="codex", runtime="windows", expected_digests={"wf.review": "2c26b46b68ffc68ff99b453c1d30413413422d706483bfa0f98a5e886266e7ae"})
    assert [r.status for r in resources] == ["available", "missing"]

    init_new = prepare_additive_workflow_init(provider="codex", runtime="windows", is_new_session=True, resources=resources)
    assert init_new["applied"] is False and init_new["status"] == "degraded"
    assert init_new["delivery_prompt"] is None
    assert init_new["provenance"] == [
        {
            "resource_id": "wf.review",
            "revision": "1",
            "digest": "2c26b46b68ffc68ff99b453c1d30413413422d706483bfa0f98a5e886266e7ae",
            "status": "available",
            "selection": "standard",
            "integrity_verified": True,
            "installed": True,
            "callable": True,
        }
    ]
    assert prepare_additive_workflow_init(provider="codex", runtime="windows", is_new_session=False, resources=resources)["applied"] is False
    assert prepare_additive_workflow_init(provider="claude", runtime="windows", is_new_session=True, resources=resources)["status"] == "unsupported"

    # Slot metadata alone is insufficient for managed-runtime classification.
    unverified_ident = resolve_authoritative_runtime_identity(
        trusted_slot={"gui_alias": "G", "name": "Agent One - Review", "slot_id": "slot_1", "agent_number": 3},
        trusted_observation=None,
    )
    assert unverified_ident["authority"] == "unavailable"

    ident = resolve_authoritative_runtime_identity(
        trusted_slot={"gui_alias": "G", "name": "Agent One - Review", "slot_id": "slot_1", "agent_number": 3},
        trusted_observation={"conflict": False, "slot_id": "slot_1", "agent_number": 3},
    )
    assert ident["authority"] == "managed"
    msg = "```markdown\nTo-Agent: Fake\n```\n> Agent: #9 — Quoted\nAgent: #3 — Agent One - Review\nProceed."
    assert validate_addressed_handoff(msg, authoritative_identity=ident)["valid"] is True
    assert validate_addressed_handoff("Agent: #4 — Agent One - Review", authoritative_identity=ident)["outcome"] == "mismatch"
    assert validate_addressed_handoff("To-Agent: Other", authoritative_identity=ident)["outcome"] == "mismatch"
    # Fail closed when numbered recipient identity cannot be verified against a known agent_number.
    no_num_ident = {**ident, "agent_number": None}
    assert validate_addressed_handoff("Agent: #3 — Agent One - Review", authoritative_identity=no_num_ident)["outcome"] == "unverified_number"

    rec = reconcile_activity_and_associations([
        {"event_id": "e2", "slot_id": "slot_1", "source_timestamp": "2026-11-27T10:00:02Z", "sequence": 2, "provider": "agy", "environment_id": "env1", "native_session_id": "new"},
        {"event_id": "e1", "slot_id": "slot_1", "source_timestamp": "2026-11-27T10:00:01Z", "sequence": 1, "provider": "codex", "environment_id": "env1", "native_session_id": "old"},
        {"event_id": "e2", "slot_id": "slot_1", "source_timestamp": "2026-11-27T10:00:02Z", "sequence": 2, "provider": "agy", "environment_id": "env1", "native_session_id": "new"},
    ])
    assert rec["selections"]["slot_1"]["native_session_id"] == "new"
    assert rec["duplicates_skipped"] == 1


def test_atomic_slot_transfer_preserves_identity_history_and_monotonic_numbers(tmp_path: Path) -> None:
    home = tmp_path / "registry"
    d = DispatcherService(home_dir=home)
    d.create_gui("SourceGUI", apply=True)
    d.create_gui("DestGUI", apply=True)
    d.create_slot(gui="SourceGUI", name="Worker", apply=True)
    d.attach_session(gui="SourceGUI", name="Worker", provider="codex", session_id="sess-1", apply=True)
    d.set_workflow_type(gui="SourceGUI", agent="Worker", workflow_type="handoff", apply=True)
    before = d.get_slot(gui="SourceGUI", name="Worker")
    src_num = before["agent_number"]

    transferred = d.transfer_slot(gui="SourceGUI", name="Worker", destination_gui="DestGUI", apply=True)
    assert transferred["details"]["destination_agent_number"] == 1
    moved = d.get_slot(gui="DestGUI", name="Worker")
    assert moved["slot_id"] == before["slot_id"]
    assert moved["current"]["native_session_id"] == "sess-1"
    assert moved["workflow_type"] == "handoff"

    # Transfer back allocates a new monotonic number in SourceGUI without reusing src_num.
    d.transfer_slot(gui="DestGUI", name="Worker", destination_gui="SourceGUI", apply=True)
    returned = d.get_slot(gui="SourceGUI", name="Worker")
    assert returned["agent_number"] > src_num

    d.materializer.rebuild_from_spools()
    assert d.get_slot(gui="SourceGUI", name="Worker")["agent_number"] == returned["agent_number"]


def test_dispatcher_workflow_init_and_pane_run_expected_identity_guard(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "registry"
    d = DispatcherService(home_dir=home)
    bridge = SimpleNamespace(
        list_resources=lambda _p, _r, *, selection="standard": [
            {"resource_id": "wf.init", "revision": "2", "digest": "2c26b46b68ffc68ff99b453c1d30413413422d706483bfa0f98a5e886266e7ae", "content": "foo", "installed": True, "callable": True, "runtime_verified": True}
        ],
        read_resource=lambda _rid, _rev=None, *, selection="standard": None,
    )
    d.workflow_bridge = bridge
    d.create_gui("G", apply=True)
    d.create_slot(gui="G", name="A", apply=True)
    d.set_workflow_type(gui="G", agent="A", workflow_type="standard", apply=True)
    launch = d.prepare_start(gui="G", name="A", provider="codex", apply=True)
    prep = d.prepare_new_session_workflow(
        slot_id=launch["details"]["slot_id"],
        launch_id=launch["details"]["launch_id"],
        provider="codex",
        environment_id=launch["details"]["environment_id"],
        bridge=d.workflow_bridge,
    )
    assert prep["applied"] is True
    d.confirm_workflow_init_delivered(
        slot_id=launch["details"]["slot_id"],
        launch_id=launch["details"]["launch_id"],
        provider="codex",
        environment_id=launch["details"]["environment_id"],
        session_id="exact-1",
        provenance=prep["provenance"],
    )
    outcomes = [
        json.loads(r["payload_json"]).get("delivery_state")
        for r in d._rows("SELECT payload_json FROM activity_events WHERE event_type = 'dispatcher.process_observed'")
    ]
    assert outcomes == ["prepared", "delivered"]

    d.attach_session(
        gui="G", name="A", provider="codex", session_id="exact-1",
        environment_selector=launch["details"]["environment_id"], launch_id=launch["details"]["launch_id"], apply=True,
    )
    parser = build_parser()
    slot = d.get_slot(gui="G", name="A")
    with pytest.raises(ContinuityError, match="selection changed"):
        dispatch(
            parser.parse_args([
                "-H", str(home), "pane-run", "-s", slot["slot_id"],
                "--expected-provider", "codex",
                "--expected-environment", slot["current"]["environment_id"],
                "--expected-session-id", "stale-id",
            ]),
            parser, input_stream=StringIO(), output_stream=StringIO(),
        )


def test_end_to_end_workflow_delivery_transfer_handoff_and_reconcile_cli(tmp_path: Path, monkeypatch) -> None:
    import subprocess

    home = tmp_path / "registry"
    d = DispatcherService(home_dir=home)
    d.create_gui("SrcGUI", apply=True)
    d.create_gui("DstGUI", apply=True)
    d.create_slot(gui="SrcGUI", name="Worker One", apply=True)
    d.set_workflow_type(gui="SrcGUI", agent="Worker One", workflow_type="handoff", apply=True)
    selections: list[str] = []
    resource_content = " canonical workflow instructions \n"
    resource_digest = hashlib.sha256(resource_content.encode("utf-8")).hexdigest()
    bridge = SimpleNamespace(
        list_resources=lambda _p, _r, *, selection="standard": selections.append(selection) or [
            {
                "resource_id": "workflow.handoff",
                "revision": resource_digest[:12],
                "digest": resource_digest,
                "content": resource_content,
                "installed": True,
                "callable": True,
                "runtime_verified": False,
                "supported": True,
            }
        ],
        read_resource=lambda _rid, _rev=None, *, selection="standard": None,
    )
    d.workflow_bridge = bridge
    monkeypatch.setattr("agent_continuity.workflows.LocalAgentBridgeWorkflowAdapter", lambda: bridge)

    # 1) End-to-end new codex launch: delivers prepared workflow instructions in bootstrap_argv.
    monkeypatch.setattr(
        "agent_continuity.dispatcher_cli._native_argv",
        lambda _dispatcher, provider, *_args, **_kwargs: [provider],
    )
    captured_argvs: list[list[str]] = []
    codex_allocations = iter(("codex-new-1", "codex-new-3", "codex-new-4"))

    def fake_bootstrap(argv, **_kw):
        captured_argvs.append(list(argv))
        if argv[0] == "agy":
            stdout = '{"conversation_id":"agy-new-2","status":"SUCCESS"}\n'
        else:
            stdout = ('{"type":"thread.started","thread_id":"' + next(codex_allocations)
                      + '"}\n{"type":"turn.completed"}\n')
        return subprocess.CompletedProcess(
            argv, 0, stdout=stdout, stderr=""
        )

    monkeypatch.setattr("agent_continuity.dispatcher_cli._run_provider_with_progress", fake_bootstrap)
    monkeypatch.setattr("agent_continuity.dispatcher_cli._run_provider_process", lambda argv, **_kw: captured_argvs.append(list(argv)) or subprocess.CompletedProcess(argv, 0))
    parser = build_parser()
    first_instruction = tmp_path / "one" / "instructions.txt"
    second_instruction = tmp_path / "two" / "instructions.txt"
    first_instruction.parent.mkdir()
    second_instruction.parent.mkdir()
    first_instruction.write_bytes(b"\nFirst custom instructions with exact edge whitespace. \n")
    second_instruction.write_bytes(b"Second custom instructions.\n")
    first_content = first_instruction.read_bytes().decode("utf-8")
    second_content = second_instruction.read_bytes().decode("utf-8")
    dry_preview = StringIO()
    assert dispatch(parser.parse_args([
        "-H", str(home), "start", "SrcGUI", "Worker One", "-p", "codex", "-W", "hybrid",
        "-I", str(first_instruction), "--instructions-file", str(second_instruction), "-d", "-j",
    ]), parser, input_stream=StringIO(), output_stream=dry_preview) == 0
    dry_json = json.loads(dry_preview.getvalue())
    instruction_preview = dry_json["launch_preview"]["session_instructions"]
    assert instruction_preview["status"] == "ready"
    assert [item["path"] for item in instruction_preview["custom_files"]] == [
        str(first_instruction.resolve()), str(second_instruction.resolve()),
    ]
    assert first_content not in dry_preview.getvalue() and second_content not in dry_preview.getvalue()
    assert dispatch(parser.parse_args([
        "-H", str(home), "start", "SrcGUI", "Worker One", "-p", "codex", "-N", "-a",
        "-W", "hybrid", "--instruction-file", str(first_instruction), "--instructions-file", str(second_instruction),
    ]), parser, input_stream=StringIO(), output_stream=StringIO()) == 0
    assert len(captured_argvs) == 2
    assert selections == ["hybrid", "hybrid", "hybrid"]
    assert resource_content in captured_argvs[0][-1]
    assert first_content in captured_argvs[0][-1]
    assert second_content in captured_argvs[0][-1]
    assert captured_argvs[0][-1].index(first_content) < captured_argvs[0][-1].index(second_content)
    assert "workflow." not in " ".join(captured_argvs[1])
    states = [
        json.loads(r["payload_json"]).get("delivery_state")
        for r in d._rows("SELECT payload_json FROM activity_events WHERE event_type = 'dispatcher.process_observed'")
        if json.loads(r["payload_json"]).get("delivery_state")
    ]
    assert states == ["prepared", "delivered"]
    persisted_payloads = "\n".join(
        row["payload_json"] for row in d._rows("SELECT payload_json FROM activity_events")
    )
    assert first_content not in persisted_payloads
    assert second_content not in persisted_payloads
    delivered = [
        json.loads(r["payload_json"])
        for r in d._rows("SELECT payload_json FROM activity_events WHERE event_type = 'dispatcher.process_observed'")
        if json.loads(r["payload_json"]).get("delivery_state") == "delivered"
    ][0]
    assert delivered["native_session_id"] == "codex-new-1"
    assert delivered["resource_snapshot"] == {
        "schema_version": 2,
        "selection": "hybrid",
        "resources": [
            {"id": "workflow.handoff", "revision": resource_digest[:12], "sha256": resource_digest},
            {"id": "custom:" + hashlib.sha256(os.path.normcase(str(first_instruction.resolve())).encode("utf-8")).hexdigest(),
             "revision": hashlib.sha256(first_content.encode("utf-8")).hexdigest()[:12],
             "sha256": hashlib.sha256(first_content.encode("utf-8")).hexdigest(),
             "kind": "custom_file", "path": str(first_instruction.resolve())},
            {"id": "custom:" + hashlib.sha256(os.path.normcase(str(second_instruction.resolve())).encode("utf-8")).hexdigest(),
             "revision": hashlib.sha256(second_content.encode("utf-8")).hexdigest()[:12],
             "sha256": hashlib.sha256(second_content.encode("utf-8")).hexdigest(),
             "kind": "custom_file", "path": str(second_instruction.resolve())},
        ],
    }
    source_slot = d.get_slot(gui="SrcGUI", name="Worker One")
    portable_snapshot = d.get_portable_launch_context(
        slot_id=source_slot["slot_id"], provider="codex",
        environment_id=source_slot["current"]["environment_id"], session_id="codex-new-1",
    )
    assert portable_snapshot["workflow_resource_snapshot"] == delivered["resource_snapshot"]
    assert "workflow_custom_instruction_path" not in portable_snapshot
    assert portable_snapshot["workflow_custom_instruction_paths"] == [
        str(first_instruction.resolve()), str(second_instruction.resolve()),
    ]
    from agent_continuity.dispatcher_cli import _add_instruction_preview

    inherited_preview = {
        "environment": {"id": source_slot["current"]["environment_id"], "runtime_kind": "windows"},
        "cwd": str(tmp_path),
    }
    source_identity = ("codex", source_slot["current"]["environment_id"], "codex-new-1")
    _add_instruction_preview(
        d, inherited_preview, provider="agy", workflow_selection="hybrid", instruction_paths=(),
        replacement_authorized=False, source_slot_id=source_slot["slot_id"], expected_source=source_identity,
    )
    inherited_instructions = inherited_preview["session_instructions"]
    assert inherited_instructions["status"] == "ready"
    assert [item["path"] for item in inherited_instructions["custom_files"]] == [
        str(first_instruction.resolve()), str(second_instruction.resolve()),
    ]
    original_first_bytes = first_instruction.read_bytes()
    first_instruction.write_bytes(b"changed before destination preview\n")
    changed_preview = {
        "environment": {"id": source_slot["current"]["environment_id"], "runtime_kind": "windows"},
        "cwd": str(tmp_path),
    }
    _add_instruction_preview(
        d, changed_preview, provider="agy", workflow_selection="hybrid", instruction_paths=(),
        replacement_authorized=False, source_slot_id=source_slot["slot_id"], expected_source=source_identity,
    )
    assert changed_preview["session_instructions"]["status"] != "ready"
    replacement_preview = {
        "environment": {"id": source_slot["current"]["environment_id"], "runtime_kind": "windows"},
        "cwd": str(tmp_path),
    }
    _add_instruction_preview(
        d, replacement_preview, provider="agy", workflow_selection="hybrid",
        instruction_paths=(str(first_instruction), str(second_instruction)),
        replacement_authorized=True, source_slot_id=source_slot["slot_id"], expected_source=source_identity,
    )
    assert replacement_preview["session_instructions"]["status"] == "ready"
    pending_count = d._row("SELECT COUNT(*) AS count FROM dispatcher_pending_launches WHERE status = 'pending'")["count"]
    parser = build_parser()
    class TtyStringIO(StringIO):
        def isatty(self):
            return True

    try:
        with pytest.raises(ContinuityError, match="Requested instruction resources"):
            dispatch(parser.parse_args([
                "-H", str(home), "start", "SrcGUI", "Worker One", "-p", "codex", "-N", "-a",
            ]), parser, input_stream=StringIO(), output_stream=StringIO())
        from agent_continuity.dispatcher_cli import _create_agent_after_exit

        monkeypatch.setattr("agent_continuity.dispatcher_cli._ask_confirmation", lambda *_a, **_k: True)
        with pytest.raises(ContinuityError, match="Requested instruction resources"):
            _create_agent_after_exit(
                d, source_slot,
                input_stream=TtyStringIO(f"Worker Six\n1\n{tmp_path}\n"), output_stream=TtyStringIO(),
            )
    finally:
        first_instruction.write_bytes(original_first_bytes)
    assert d._row("SELECT COUNT(*) AS count FROM dispatcher_pending_launches WHERE status = 'pending'")["count"] == pending_count
    guarded_count = len(captured_argvs)
    with pytest.raises(ContinuityError, match="exact-session resume never replays"):
        dispatch(parser.parse_args([
            "-H", str(home), "start", "SrcGUI", "Worker One", "-p", "codex", "-I", str(first_instruction), "-a",
        ]), parser, input_stream=StringIO(), output_stream=StringIO())
    assert len(captured_argvs) == guarded_count
    d.materializer.rebuild_from_spools()
    rebuilt_snapshot = d.get_portable_launch_context(
        slot_id=source_slot["slot_id"], provider="codex",
        environment_id=source_slot["current"]["environment_id"], session_id="codex-new-1",
    )
    assert rebuilt_snapshot["workflow_resource_snapshot"] == delivered["resource_snapshot"]
    assert "workflow_custom_instruction_path" not in rebuilt_snapshot
    assert rebuilt_snapshot["workflow_custom_instruction_paths"] == [
        str(first_instruction.resolve()), str(second_instruction.resolve()),
    ]

    # A new cross-provider slot inherits the exact workflow selection and verifies the saved resource digest.
    second_launch = d.prepare_start(gui="SrcGUI", name="Worker Two", provider="agy", cwd=str(tmp_path), apply=True)
    from agent_continuity.dispatcher_cli import _run_pane

    try:
        run_result = _run_pane(
            d, slot_id=second_launch["details"]["slot_id"], launch_id=second_launch["details"]["launch_id"],
            input_stream=StringIO(), output_stream=StringIO(), show_summary=False,
            transition_source={"slot_id": source_slot["slot_id"],
                              "expected_source": ("codex", rebuilt_snapshot["runtime_identity"]["environment_id"],
                                                  "codex-new-1")},
        )
    except ContinuityError as exc:
        pytest.fail(f"cross-provider workflow restore failed: {exc}; detail={exc.detail}")
    assert run_result == 0
    assert selections == ["hybrid"] * 6 + ["handoff"] * 2 + ["hybrid"]
    assert resource_content in " ".join(captured_argvs[-2])
    assert first_content in " ".join(captured_argvs[-2])
    assert second_content in " ".join(captured_argvs[-2])
    agy_slot = d.get_slot(gui="SrcGUI", name="Worker Two")
    agy_snapshot = d.get_portable_launch_context(
        slot_id=agy_slot["slot_id"], provider="agy", environment_id=agy_slot["current"]["environment_id"],
        session_id="agy-new-2",
    )
    assert agy_snapshot["workflow_resource_snapshot"] == delivered["resource_snapshot"]

    # Changing the workflow selection does not discard independently selected custom files.
    third_launch = d.prepare_start(gui="SrcGUI", name="Worker Three", provider="codex", cwd=str(tmp_path), apply=True)
    assert _run_pane(
        d, slot_id=third_launch["details"]["slot_id"], launch_id=third_launch["details"]["launch_id"],
        input_stream=StringIO(), output_stream=StringIO(), show_summary=False,
        transition_source={
            "slot_id": agy_slot["slot_id"],
            "expected_source": ("agy", agy_slot["current"]["environment_id"], "agy-new-2"),
            "allow_inactive_source": True,
        },
        workflow_selection="goal",
    ) == 0
    assert selections[-1] == "goal"
    goal_payload = next(argv[-1] for argv in reversed(captured_argvs) if argv[0] == "codex" and "exec" in argv)
    assert first_content in goal_payload and second_content in goal_payload
    goal_slot = d.get_slot(gui="SrcGUI", name="Worker Three")
    goal_snapshot = d.get_portable_launch_context(
        slot_id=goal_slot["slot_id"], provider="codex", environment_id=goal_slot["current"]["environment_id"],
        session_id="codex-new-3",
    )
    assert goal_snapshot["workflow_resource_snapshot"]["selection"] == "goal"
    assert goal_snapshot["workflow_custom_instruction_paths"] == [
        str(first_instruction.resolve()), str(second_instruction.resolve()),
    ]

    # Claude has no qualified additive workflow bootstrap; refuse without spawning it.
    d.create_gui("ClaudeGUI", apply=True)
    claude_launch = d.prepare_start(gui="ClaudeGUI", name="Reviewer", provider="claude", cwd=str(tmp_path), apply=True)
    guarded_invocations = len(captured_argvs)
    with pytest.raises(ContinuityError, match="cannot be delivered to claude"):
        _run_pane(
            d, slot_id=claude_launch["details"]["slot_id"], launch_id=claude_launch["details"]["launch_id"],
            input_stream=StringIO(), output_stream=StringIO(), show_summary=False,
            transition_source={
                "slot_id": agy_slot["slot_id"],
                "expected_source": ("agy", agy_slot["current"]["environment_id"], "agy-new-2"),
            },
        )
    assert len(captured_argvs) == guarded_invocations
    assert d._row(
        "SELECT status FROM dispatcher_pending_launches WHERE launch_id = ?",
        (claude_launch["details"]["launch_id"],),
    )["status"] == "failed"

    # Changed instruction bytes block replacement before bootstrap or provider execution.
    first_instruction.write_text("changed after the exact session snapshot\n", encoding="utf-8")
    fourth_launch = d.prepare_start(gui="SrcGUI", name="Worker Four", provider="codex", cwd=str(tmp_path), apply=True)
    guarded_invocations = len(captured_argvs)
    with pytest.raises(ContinuityError, match="Saved workflow resources changed"):
        _run_pane(
            d, slot_id=fourth_launch["details"]["slot_id"], launch_id=fourth_launch["details"]["launch_id"],
            input_stream=StringIO(), output_stream=StringIO(), show_summary=False,
            transition_source={
                "slot_id": goal_slot["slot_id"],
                "expected_source": ("codex", goal_slot["current"]["environment_id"], "codex-new-3"),
                "source_state": "inactive", "destination_state": "active", "provenance": "post_exit_new_agent",
            },
        )
    assert len(captured_argvs) == guarded_invocations

    # The explicit replacement switch accepts changed bytes while retaining other selected resources.
    fifth_launch = d.prepare_start(gui="SrcGUI", name="Worker Five", provider="codex", cwd=str(tmp_path), apply=True)
    assert _run_pane(
        d, slot_id=fifth_launch["details"]["slot_id"], launch_id=fifth_launch["details"]["launch_id"],
        input_stream=StringIO(), output_stream=StringIO(), show_summary=False,
        transition_source={
            "slot_id": goal_slot["slot_id"],
            "expected_source": ("codex", goal_slot["current"]["environment_id"], "codex-new-3"),
        },
        workflow_selection="goal",
        custom_instruction_paths=(str(first_instruction), str(second_instruction)),
        allow_instruction_replacement=True,
    ) == 0
    replacement_payload = next(
        argv[-1] for argv in reversed(captured_argvs) if argv[0] == "codex" and "exec" in argv
    )
    assert "changed after the exact session snapshot" in replacement_payload
    assert second_content in replacement_payload

    # 2) CLI transfer preview, apply, collision, and transfer-back without number reuse.
    out = StringIO()
    assert dispatch(parser.parse_args(["-H", str(home), "transfer", "-g", "SrcGUI", "-n", "Worker One", "-t", "DstGUI", "-d", "-j"]), parser, input_stream=StringIO(), output_stream=out) == 0
    assert json.loads(out.getvalue())["applied"] is False
    assert d.get_slot(gui="SrcGUI", name="Worker One")["agent_number"] == 1

    out = StringIO()
    assert dispatch(parser.parse_args(["-H", str(home), "transfer", "-g", "SrcGUI", "-n", "Worker One", "-t", "DstGUI", "-a", "-j"]), parser, input_stream=StringIO(), output_stream=out) == 0
    assert json.loads(out.getvalue())["applied"] is True
    assert d.get_slot(gui="DstGUI", name="Worker One")["agent_number"] == 1

    assert dispatch(parser.parse_args(["-H", str(home), "transfer", "-g", "DstGUI", "-n", "Worker One", "-t", "SrcGUI", "-a"]), parser, input_stream=StringIO(), output_stream=StringIO()) == 0
    assert d.get_slot(gui="SrcGUI", name="Worker One")["agent_number"] == 6
    d.create_slot(gui="DstGUI", name="Worker One", apply=True)
    with pytest.raises(ContinuityError, match="already has an agent"):
        dispatch(parser.parse_args(["-H", str(home), "transfer", "-g", "SrcGUI", "-n", "Worker One", "-t", "DstGUI", "-a"]), parser, input_stream=StringIO(), output_stream=StringIO())

    # 3) Read-only handoff-validate CLI fails closed when runtime observation is absent, succeeds when observed, and creates no locks.
    locks_dir = home / "locks"
    before_locks = set(locks_dir.iterdir()) if locks_dir.exists() else set()
    out = StringIO()
    rc = dispatch(parser.parse_args(["-H", str(home), "handoff-validate", "-g", "SrcGUI", "-n", "Worker One", "--text", "Agent: #6 — Worker One", "-j"]), parser, input_stream=StringIO(), output_stream=out)
    assert rc == 2
    assert json.loads(out.getvalue())["identity"]["authority"] == "unavailable"
    monkeypatch.setattr(
        DispatcherService,
        "observe_runtime_session",
        lambda *_a, **_kw: SimpleNamespace(
            management=ManagementState.MANAGED,
            process_liveness=ProcessLiveness.RUNNING,
            process_session_match=MatchStatus.EXACT,
            pids=(4242,),
        ),
    )
    out = StringIO()
    rc = dispatch(parser.parse_args(["-H", str(home), "handoff-validate", "-g", "SrcGUI", "-n", "Worker One", "--text", "Agent: #6 — Worker One", "-j"]), parser, input_stream=StringIO(), output_stream=out)
    assert rc == 0
    assert json.loads(out.getvalue())["identity"]["authority"] == "managed"
    after_locks = set(locks_dir.iterdir()) if locks_dir.exists() else set()
    assert after_locks == before_locks

    # 4) Reconcile CLI replays persisted events without overwriting current selection with late observation.
    slot = d.get_slot(gui="SrcGUI", name="Worker One")
    rec = d.reconcile_late_activity(
        slot_id=slot["slot_id"],
        observed_events=[{"event_id": "late-1", "slot_id": slot["slot_id"], "source_timestamp": "2020-01-01T00:00:00Z", "sequence": 1, "provider": "agy", "environment_id": slot["current"]["environment_id"], "native_session_id": "stale-old"}],
    )
    assert rec["selected_session_preserved"] is True and rec["replaced"] is False
    out = StringIO()
    assert dispatch(parser.parse_args(["-H", str(home), "reconcile", "--slot-id", slot["slot_id"], "-j"]), parser, input_stream=StringIO(), output_stream=out) == 0
    assert json.loads(out.getvalue())["selected_session_preserved"] is True


def test_slot_workflow_types_preserved_without_implicit_goal_activation_or_resume_replay(tmp_path: Path) -> None:
    """D4-03.3 / D4-03.5 / D4-04: preserve slot types across transfer/rebuild, reject Claude init, and never replay on resume."""
    home = tmp_path / "home"
    d = DispatcherService(home_dir=home)
    d.create_gui(alias="GUI-A", apply=True)
    d.create_gui(alias="GUI-B", apply=True)

    expected_types = {"w-std": "standard", "w-ho": "handoff", "w-goal": "goal", "w-none": None}
    for name, wtype in expected_types.items():
        d.create_slot(gui="GUI-A", name=name, apply=True)
        if wtype is not None:
            d.set_workflow_type(gui="GUI-A", agent=name, workflow_type=wtype, apply=True)
        d.transfer_slot(gui="GUI-A", name=name, destination_gui="GUI-B", apply=True)

    d.continuity.rebuild_index(apply=True)
    reopened = DispatcherService(home_dir=home)
    for name, wtype in expected_types.items():
        assert reopened.get_slot(gui="GUI-B", name=name)["workflow_type"] == wtype

    reopened.set_workflow_type(gui="GUI-B", agent="w-goal", workflow_type=None, apply=True)
    assert reopened.get_slot(gui="GUI-B", name="w-goal")["workflow_type"] is None

    goal_resource = ResourceStatus(
        resource_id="workflow.goal", revision="v1", digest="sha256:goal",
        provider="codex", runtime="windows", status="available",
        installed=True, callable=True, runtime_verified=False,
        content="Goal instructions.",
    )
    goal_prep = prepare_additive_workflow_init(
        provider="codex", runtime="windows", is_new_session=True,
        resources=[goal_resource], selection="goal",
    )
    assert goal_prep["applied"] is True
    assert "--goal" not in (goal_prep["delivery_prompt"] or "")

    resume_prep = prepare_additive_workflow_init(
        provider="codex", runtime="windows", is_new_session=False,
        resources=[goal_resource], selection="goal",
        custom_instruction_paths=[str(tmp_path / "custom.md")],
    )
    assert resume_prep["applied"] is False
    assert resume_prep["status"] == "skipped_resume"
    assert resume_prep["reason"] == "resume_never_replays_init"
    assert resume_prep["prompt_submitted"] is False

    claude_prep = prepare_additive_workflow_init(
        provider="claude", runtime="windows", is_new_session=True,
        resources=[goal_resource], selection="goal",
    )
    assert claude_prep["applied"] is False
    assert claude_prep["status"] == "unsupported"
    assert claude_prep["provider_snapshot_status"] == "unsupported"


def test_llmd_64_91_restart_rebuild_preserves_workflow_provenance_without_permission_widening(tmp_path: Path) -> None:
    """LLMD-64-91: restart/rebuild preserves workflow provenance and stale-reference fails closed without partial delivery."""
    home = tmp_path / "home"
    d = DispatcherService(home_dir=home)
    d.create_gui(alias="GUI", apply=True)
    slot = d.create_slot(gui="GUI", name="Worker", apply=True)["details"]
    d.set_workflow_type(gui="GUI", agent="Worker", workflow_type="handoff", apply=True)
    launch = d.begin_launch(
        gui="GUI", name="Worker", provider="codex",
        cwd=str(tmp_path), apply=True,
    )["details"]
    d.confirm_workflow_init_delivered(
        slot_id=slot["slot_id"], launch_id=launch["launch_id"],
        provider="codex", environment_id=launch["environment_id"],
        session_id="codex-session-1",
        provenance=[{"resource_id": "workflow.handoff", "digest": "sha256:abc", "revision": "v1"}],
        resource_snapshot={"resources": [{"id": "workflow.handoff", "sha256": "sha256:abc"}]},
    )

    d.continuity.rebuild_index(apply=True)
    reopened = DispatcherService(home_dir=home)
    assert reopened.get_slot(gui="GUI", name="Worker")["workflow_type"] == "handoff"
    observed = [
        json.loads(row["payload_json"])
        for row in reopened._rows("SELECT payload_json FROM activity_events WHERE event_type = 'dispatcher.process_observed'")
    ]
    assert any(item.get("outcome") == "workflow_init_delivered" and item.get("native_session_id") == "codex-session-1" for item in observed)

    stale_prep = prepare_additive_workflow_init(
        provider="codex", runtime="windows", is_new_session=True,
        resources=[
            ResourceStatus(
                resource_id="workflow.handoff", revision="v1", digest="sha256:new",
                provider="codex", runtime="windows", status="changed",
                installed=True, callable=True, runtime_verified=False,
            )
        ],
        selection="handoff",
        expected_digests={"workflow.handoff": "sha256:abc"},
    )
    assert stale_prep["applied"] is False
    assert stale_prep["prompt_submitted"] is False
    assert stale_prep["limitations"]
