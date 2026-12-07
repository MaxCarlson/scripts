"""Deterministic offline qualification for Codex A5 messaging and native goal adapters."""

from __future__ import annotations

import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Event
from types import SimpleNamespace

import pytest

from agent_continuity.messaging import (
    DeliveryStatus,
    MessageStore,
    RecipientSnapshot,
    TransportOutcome,
)
from agent_continuity.messaging_transports import (
    CodexAppServerTransport,
    CodexOwnerDiscoveryError,
    CodexQueueCliTransport,
    deliver_one,
    discover_codex_app_server_owner,
)
from agent_continuity.native_goals import (
    CodexNativeGoalAdapter,
    NativeGoalError,
    observe_plain_objective_goal_fallback,
)


def _codex_recipient(thread_id: str = "thread-codex-1") -> RecipientSnapshot:
    return RecipientSnapshot(
        gui_id="gui-1",
        gui_alias="Research",
        slot_id="slot-1",
        agent_name="builder",
        agent_number=1,
        environment_id="env-1",
        runtime_kind="windows",
        provider="codex",
        native_session_id=thread_id,
        terminal_session_id="term-1",
        terminal_launch_id="launch-1",
        provider_process_pid=101,
        provider_process_started_ns=9001,
        provider_process_precision_ns=0,
        activation_id="act-1",
        activation_sequence=1,
        observed_at="2026-12-06T20:00:00Z",
    )


class _FakeRpcClient:
    def __init__(self, handler):
        self._handler = handler
        self.calls: list[tuple[str, dict[str, object]]] = []

    def request(self, method: str, params: dict[str, object]) -> object:
        self.calls.append((method, params))
        return self._handler(method, params)


def test_codex_queue_cli_never_resumes_and_treats_enqueue_as_uncertain() -> None:
    recorded_argvs: list[list[str]] = []

    def fake_runner(argv: list[str], *, timeout_seconds: float) -> subprocess.CompletedProcess[str]:
        recorded_argvs.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="queued\n", stderr="")

    transport = CodexQueueCliTransport(
        executable="codex",
        remote_addr="ws://127.0.0.1:4242",
        cwd="C:/repo",
        runner=fake_runner,
    )
    recipient = _codex_recipient()
    assert transport.capability(recipient).supported is True

    receipt = transport.deliver(recipient, "ping", start_idle_turn=False)
    assert receipt.outcome is TransportOutcome.UNCERTAIN
    assert receipt.detail == "codex_queue_accepted_model_visibility_unconfirmed"
    assert recorded_argvs == [[
        "codex", "queue", "--thread", "thread-codex-1", "--message", "ping",
        "--remote", "ws://127.0.0.1:4242", "-C", "C:/repo",
    ]]
    assert "--resume" not in recorded_argvs[0]

    # Implicit resume / idle turn-start is forbidden.
    forbidden = transport.deliver(recipient, "ping", start_idle_turn=True)
    assert forbidden.outcome is TransportOutcome.FAILED
    assert forbidden.detail == "codex_queue_forbids_implicit_resume_or_turn_start"


def test_codex_queue_cli_handles_rejection_and_timeouts() -> None:
    def reject_runner(argv: list[str], *, timeout_seconds: float) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="thread not found")

    def timeout_runner(argv: list[str], *, timeout_seconds: float) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, timeout_seconds)

    recipient = _codex_recipient()
    assert CodexQueueCliTransport(runner=reject_runner).deliver(
        recipient, "hi", start_idle_turn=False
    ).outcome is TransportOutcome.FAILED
    assert CodexQueueCliTransport(runner=timeout_runner).deliver(
        recipient, "hi", start_idle_turn=False
    ).outcome is TransportOutcome.UNCERTAIN


def test_codex_owner_discovery_paginates_and_extracts_active_turn() -> None:
    def handler(method: str, params: dict[str, object]) -> object:
        if method == "thread/loaded/list":
            if params.get("cursor") is None:
                return {"data": ["other-thread"], "nextCursor": "page-2"}
            return {"data": ["thread-codex-1"], "nextCursor": None}
        if method == "thread/read":
            return {
                "thread": {
                    "id": "thread-codex-1",
                    "cwd": "C:/repo",
                    "cliVersion": "0.174.0",
                    "status": {"type": "active"},
                    "canAcceptDirectInput": True,
                    "turns": [
                        {"id": "turn-1", "status": "completed", "items": []},
                        {"id": "turn-2", "status": "inProgress", "items": []},
                    ],
                }
            }
        raise AssertionError(f"Unexpected method: {method}")

    client = _FakeRpcClient(handler)
    owner = discover_codex_app_server_owner(client, _codex_recipient(), expected_cwd="C:/repo")
    assert owner.thread_id == "thread-codex-1"
    assert owner.turn_id == "turn-2"
    assert owner.cli_version == "0.174.0"
    assert owner.thread_status == "active"
    assert owner.can_accept_direct_input is True
    assert [m for m, _ in client.calls] == ["thread/loaded/list", "thread/loaded/list", "thread/read"]


def test_codex_owner_discovery_fails_closed_on_unloaded_wrong_thread_or_malformed() -> None:
    recipient = _codex_recipient()

    unloaded = _FakeRpcClient(lambda m, p: {"data": ["other"], "nextCursor": None})
    with pytest.raises(CodexOwnerDiscoveryError) as exc_info:
        discover_codex_app_server_owner(unloaded, recipient)
    assert exc_info.value.code == "codex_thread_not_loaded_on_owner"
    assert all(m != "thread/resume" for m, _ in unloaded.calls)

    wrong_thread = _FakeRpcClient(lambda m, p: (
        {"data": ["thread-codex-1"], "nextCursor": None}
        if m == "thread/loaded/list"
        else {"thread": {"id": "wrong-thread", "turns": []}}
    ))
    with pytest.raises(CodexOwnerDiscoveryError) as exc_info:
        discover_codex_app_server_owner(wrong_thread, recipient)
    assert exc_info.value.code == "codex_owner_thread_identity_mismatch"

    malformed = _FakeRpcClient(lambda m, p: {"bad": "shape"})
    with pytest.raises(CodexOwnerDiscoveryError) as exc_info:
        discover_codex_app_server_owner(malformed, recipient)
    assert exc_info.value.code == "codex_loaded_list_malformed"


def test_codex_app_server_queue_add_is_uncertain_and_forbids_turn_start() -> None:
    def handler(method: str, params: dict[str, object]) -> object:
        assert method == "thread/queue/add"
        return {
            "queuedSubmission": {
                "id": "sub-99",
                "clientUserMessageId": params["clientUserMessageId"],
                "input": params["input"],
            }
        }

    owner = SimpleNamespace(thread_id="thread-codex-1", turn_id=None, request=_FakeRpcClient(handler).request)
    transport = CodexAppServerTransport(owner, use_queue_add=True)
    receipt = transport.deliver(_codex_recipient(), "queued body", start_idle_turn=False)
    assert receipt.outcome is TransportOutcome.UNCERTAIN
    assert receipt.detail == "codex_thread_queue_accepted_model_visibility_unconfirmed"
    assert receipt.acknowledgement_id == "sub-99"

    assert transport.deliver(_codex_recipient(), "x", start_idle_turn=True).outcome is TransportOutcome.FAILED


def test_codex_delivery_one_shot_concurrency_stale_owner_and_cancellation(tmp_path) -> None:
    recipient = _codex_recipient()
    store = MessageStore(tmp_path)
    msg = store.enqueue("concurrent check", [recipient], ttl_seconds=60)
    rec_id = msg.recipients[0].recipient_id

    started = Event()
    release = Event()
    send_count = 0

    def slow_handler(method: str, params: dict[str, object]) -> object:
        nonlocal send_count
        send_count += 1
        started.set()
        release.wait(timeout=2.0)
        return {"turnId": "turn-1"}

    owner = SimpleNamespace(thread_id="thread-codex-1", turn_id="turn-1", request=slow_handler)
    transport = CodexAppServerTransport(owner)
    dispatcher = SimpleNamespace(home_dir=tmp_path)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(deliver_one, store, dispatcher, msg.message_id, rec_id, transport, revalidate=lambda *_: None)
        assert started.wait(timeout=2.0)
        f2 = pool.submit(deliver_one, store, dispatcher, msg.message_id, rec_id, transport, revalidate=lambda *_: None)
        release.set()
        r1, r2 = f1.result(timeout=2.0), f2.result(timeout=2.0)

    assert send_count == 1
    assert sum(1 for r in (r1, r2) if r is not None) == 1
    assert store.get_message(msg.message_id).recipients[0].status is DeliveryStatus.DELIVERED

    # Queue-only transport persists durable UNCERTAIN receipt and is never silently retried.
    queue_msg = store.enqueue("queue only", [recipient], ttl_seconds=60)
    queue_rec_id = queue_msg.recipients[0].recipient_id
    queue_transport = CodexQueueCliTransport(
        runner=lambda argv, **_: subprocess.CompletedProcess(argv, 0, stdout="queued\n", stderr="")
    )
    attempt = deliver_one(
        store, dispatcher, queue_msg.message_id, queue_rec_id, queue_transport, revalidate=lambda *_: None
    )
    assert attempt is not None
    assert attempt.outcome is TransportOutcome.UNCERTAIN
    assert store.get_message(queue_msg.message_id).recipients[0].status is DeliveryStatus.UNCERTAIN
    assert deliver_one(
        store, dispatcher, queue_msg.message_id, queue_rec_id, queue_transport, revalidate=lambda *_: None
    ) is None

    # Cancellation prevents subsequent delivery.
    msg2 = store.enqueue("to cancel", [recipient], ttl_seconds=60)
    store.cancel_message(msg2.message_id)
    assert deliver_one(
        store, dispatcher, msg2.message_id, msg2.recipients[0].recipient_id,
        transport, revalidate=lambda *_: None,
    ) is None


def test_codex_native_goal_adapter_lifecycle_auth_and_compaction_mismatch() -> None:
    recipient = _codex_recipient()
    state: dict[str, object] = {"goal": None}

    def handler(method: str, params: dict[str, object]) -> object:
        if method == "thread/goal/get":
            return {"goal": state["goal"]}
        if method == "thread/goal/set":
            assert params["origin"] == "user"
            goal = {
                "threadId": params["threadId"],
                "objective": params["objective"],
                "status": params["status"],
                "createdAt": 100,
                "updatedAt": 101,
                "timeUsedSeconds": 5,
                "tokensUsed": 200,
                "tokenBudget": params.get("tokenBudget"),
            }
            state["goal"] = goal
            return {"goal": goal}
        if method == "thread/goal/clear":
            assert params["origin"] == "user"
            state["goal"] = None
            return {"cleared": True}
        raise AssertionError(f"Unexpected method: {method}")

    owner = SimpleNamespace(thread_id="thread-codex-1", turn_id=None, request=_FakeRpcClient(handler).request)
    adapter = CodexNativeGoalAdapter(owner)

    # Read-only observe when unset.
    assert adapter.observe_goal(recipient).status == "none"

    # Authorization & origin='user' required.
    with pytest.raises(NativeGoalError, match="authorization"):
        adapter.set_goal(recipient, objective="Ship A5", authorized=False)
    with pytest.raises(NativeGoalError, match="authorization"):
        adapter.set_goal(recipient, objective="Ship A5", authorized=True, origin="automatic")

    # Explicit set succeeds.
    created = adapter.set_goal(recipient, objective="Ship A5", token_budget=5000, authorized=True)
    assert created.status == "active"
    assert created.goal is not None and created.goal.token_budget == 5000

    # Duplicate active objective rejected unless same-objective continuation is explicit.
    with pytest.raises(NativeGoalError) as dup_exc:
        adapter.set_goal(recipient, objective="Ship A5", authorized=True)
    assert dup_exc.value.code == "duplicate_active_goal_objective"

    # Same-objective continuation (e.g. plan revision / status update) allowed explicitly.
    paused = adapter.set_goal(
        recipient, objective="Ship A5", status="paused", authorized=True, allow_same_objective_continuation=True,
    )
    assert paused.status == "paused"

    # Different objective requires replace_existing=True.
    with pytest.raises(NativeGoalError, match="replace_existing"):
        adapter.set_goal(recipient, objective="Other goal", authorized=True)

    # Compaction & goal mismatch detection.
    mismatch = adapter.observe_goal(recipient, expected_objective="Different objective", compacted=True)
    assert mismatch.mismatch is True
    assert mismatch.reason == "compaction_goal_mismatch"

    # Clear requires authorization.
    with pytest.raises(NativeGoalError, match="authorization"):
        adapter.clear_goal(recipient, authorized=False)
    cleared = adapter.clear_goal(recipient, authorized=True)
    assert cleared.cleared is True
    assert cleared.status == "none"

    # Compaction after missing goal detects mismatch.
    missing_after_compact = adapter.observe_goal(recipient, expected_objective="Ship A5", compacted=True)
    assert missing_after_compact.mismatch is True
    assert missing_after_compact.reason == "compaction_goal_missing_after_compaction"


def test_codex_native_goal_wrong_thread_malformed_and_fallback() -> None:
    recipient = _codex_recipient()
    wrong_thread_owner = SimpleNamespace(
        thread_id="thread-codex-1",
        turn_id=None,
        request=lambda m, p: {"goal": {"threadId": "other", "objective": "x", "status": "active", "createdAt": 1, "updatedAt": 1, "timeUsedSeconds": 0, "tokensUsed": 0}},
    )
    res = CodexNativeGoalAdapter(wrong_thread_owner).observe_goal(recipient)
    assert res.status == "unknown"
    assert res.mismatch is True
    assert res.reason == "codex_goal_thread_mismatch"

    malformed_owner = SimpleNamespace(thread_id="thread-codex-1", turn_id=None, request=lambda m, p: "bad")
    assert CodexNativeGoalAdapter(malformed_owner).observe_goal(recipient).status == "unknown"

    fallback = observe_plain_objective_goal_fallback("claude", "claude-sess-1")
    assert fallback.supported is False
    assert fallback.status == "unsupported"
