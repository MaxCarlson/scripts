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
    CodexOwnerVerificationError,
    CodexQueueCliTransport,
    deliver_one,
    verify_codex_loaded_thread,
)
from agent_continuity.native_goals import (
    CodexNativeGoalAdapter,
    NativeGoalAuthorization,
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


def _auth(
    recipient: RecipientSnapshot,
    *,
    request_id: str = "req-1",
    origin: str = "user",
    authorized_by: str = "operator",
) -> NativeGoalAuthorization:
    assert recipient.activation_id is not None
    assert recipient.activation_sequence is not None
    return NativeGoalAuthorization(
        slot_id=recipient.slot_id,
        activation_id=recipient.activation_id,
        activation_sequence=recipient.activation_sequence,
        native_session_id=recipient.native_session_id,
        authorized_by=authorized_by,
        request_id=request_id,
        origin=origin,
    )


class _FakeRpcClient:
    def __init__(self, handler):
        self._handler = handler
        self.calls: list[tuple[str, dict[str, object]]] = []

    def request(self, method: str, params: dict[str, object]) -> object:
        self.calls.append((method, params))
        return self._handler(method, params)


def _verify_authoritative(client: _FakeRpcClient, recipient: RecipientSnapshot, *, expected_cwd: str | None = "C:/repo"):
    return verify_codex_loaded_thread(
        client,
        recipient,
        expected_cwd=expected_cwd,
        owner_environment_id=recipient.environment_id,
        owner_runtime_kind=recipient.runtime_kind,
        owner_process_pid=recipient.provider_process_pid,
        owner_activation_id=recipient.activation_id,
        owner_activation_sequence=recipient.activation_sequence,
    )


def test_codex_queue_cli_is_disabled_by_default_and_conservative_when_exercised() -> None:
    recipient = _codex_recipient()
    default_transport = CodexQueueCliTransport(executable="codex", remote_addr="ws://127.0.0.1:4242")
    cap = default_transport.capability(recipient)
    assert cap.supported is False
    assert cap.code == "codex_cli_queue_disabled_argv_privacy_and_lifecycle_unverified"
    with pytest.raises(ValueError, match="unavailable"):
        default_transport.deliver(recipient, "secret body", start_idle_turn=False)

    recorded_argvs: list[list[str]] = []

    def fake_runner(argv: list[str], *, timeout_seconds: float) -> subprocess.CompletedProcess[str]:
        recorded_argvs.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="queued\n", stderr="")

    isolated_transport = CodexQueueCliTransport(
        executable="codex",
        remote_addr="ws://127.0.0.1:4242",
        cwd="C:/repo",
        runner=fake_runner,
        allow_unverified_cli=True,
    )
    assert isolated_transport.capability(recipient).supported is True
    receipt = isolated_transport.deliver(recipient, "ping", start_idle_turn=False)
    assert receipt.outcome is TransportOutcome.UNCERTAIN
    assert receipt.detail == "codex_queue_accepted_model_visibility_unconfirmed"
    assert "--resume" not in recorded_argvs[0]

    forbidden = isolated_transport.deliver(recipient, "ping", start_idle_turn=True)
    assert forbidden.outcome is TransportOutcome.FAILED
    assert forbidden.detail == "codex_queue_forbids_implicit_resume_or_turn_start"


def test_codex_queue_cli_treats_nonzero_exit_empty_output_and_timeout_as_uncertain() -> None:
    recipient = _codex_recipient()

    def nonzero_runner(argv: list[str], *, timeout_seconds: float) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="ambiguous exit")

    def empty_stdout_runner(argv: list[str], *, timeout_seconds: float) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, stdout="  ", stderr="")

    def timeout_runner(argv: list[str], *, timeout_seconds: float) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, timeout_seconds)

    nonzero = CodexQueueCliTransport(runner=nonzero_runner, allow_unverified_cli=True).deliver(
        recipient, "ping", start_idle_turn=False
    )
    assert nonzero.outcome is TransportOutcome.UNCERTAIN
    assert nonzero.detail == "codex_queue_nonzero_exit_uncertain"

    empty = CodexQueueCliTransport(runner=empty_stdout_runner, allow_unverified_cli=True).deliver(
        recipient, "ping", start_idle_turn=False
    )
    assert empty.outcome is TransportOutcome.UNCERTAIN
    assert empty.detail == "codex_queue_empty_response_uncertain"

    timed_out = CodexQueueCliTransport(runner=timeout_runner, allow_unverified_cli=True).deliver(
        recipient, "ping", start_idle_turn=False
    )
    assert timed_out.outcome is TransportOutcome.UNCERTAIN
    assert timed_out.detail == "codex_queue_timeout_uncertain"


def test_codex_loaded_thread_vs_authoritative_owner_and_boundary_revalidation() -> None:
    recipient = _codex_recipient()
    turns_state: list[dict[str, object]] = [{"id": "turn-7", "status": "inProgress"}]
    direct_input = True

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
                    "canAcceptDirectInput": direct_input,
                    "turns": list(turns_state),
                }
            }
        if method == "turn/steer":
            return {"turnId": params["expectedTurnId"]}
        raise AssertionError(f"Unexpected RPC {method}")

    client = _FakeRpcClient(handler)

    # Injected-client loaded-thread check alone is NOT authoritative ownership.
    unverified_owner = verify_codex_loaded_thread(client, recipient, expected_cwd="C:/repo")
    assert unverified_owner.authoritative_owner_verified is False
    unverified_cap = CodexAppServerTransport(unverified_owner).capability(recipient)
    assert unverified_cap.supported is False
    assert unverified_cap.code == "codex_authoritative_owner_unverified"

    # Mismatched owner metadata fails closed.
    with pytest.raises(CodexOwnerVerificationError, match="PID"):
        verify_codex_loaded_thread(
            client,
            recipient,
            owner_environment_id=recipient.environment_id,
            owner_runtime_kind=recipient.runtime_kind,
            owner_process_pid=9999,
            owner_activation_id=recipient.activation_id,
            owner_activation_sequence=recipient.activation_sequence,
        )

    # Full matching owner binding succeeds.
    owner = _verify_authoritative(client, recipient)
    assert owner.authoritative_owner_verified is True
    assert owner.turn_id == "turn-7"
    transport = CodexAppServerTransport(owner)
    assert transport.capability(recipient).supported is True

    # Execution-boundary revalidation blocks delivery if the turn changed before steer.
    turns_state[:] = [{"id": "turn-8", "status": "inProgress"}]
    drift_receipt = transport.deliver(recipient, "hello", start_idle_turn=False)
    assert drift_receipt.outcome is TransportOutcome.FAILED
    assert drift_receipt.detail == "codex_expected_turn_changed"
    assert not any(call[0] == "turn/steer" for call in client.calls)

    # Restore turn-7 and disable direct input: boundary check blocks before mutation.
    turns_state[:] = [{"id": "turn-7", "status": "inProgress"}]
    direct_input = False
    disabled_receipt = transport.deliver(recipient, "hello", start_idle_turn=False)
    assert disabled_receipt.outcome is TransportOutcome.FAILED
    assert disabled_receipt.detail == "codex_direct_input_disabled"


def test_codex_app_server_queue_add_never_equates_enqueue_with_model_visibility() -> None:
    recipient = _codex_recipient()

    def handler(method: str, params: dict[str, object]) -> object:
        if method == "thread/loaded/list":
            return {"data": ["thread-codex-1"], "nextCursor": None}
        if method == "thread/read":
            return {"thread": {"id": "thread-codex-1", "cwd": "C:/repo", "turns": []}}
        if method == "thread/queue/add":
            return {
                "queuedSubmission": {
                    "id": "q-123",
                    "clientUserMessageId": params["clientUserMessageId"],
                    "input": params["input"],
                }
            }
        raise AssertionError(f"Unexpected method: {method}")

    client = _FakeRpcClient(handler)
    owner = _verify_authoritative(client, recipient)
    transport = CodexAppServerTransport(owner, use_queue_add=True)
    assert transport.capability(recipient).code == "codex_exact_existing_thread_queue"

    receipt = transport.deliver(recipient, "queued msg", start_idle_turn=False)
    assert receipt.outcome is TransportOutcome.UNCERTAIN
    assert receipt.detail == "codex_thread_queue_accepted_model_visibility_unconfirmed"
    assert receipt.acknowledgement_id == "q-123"

    forbidden = transport.deliver(recipient, "queued msg", start_idle_turn=True)
    assert forbidden.outcome is TransportOutcome.FAILED
    assert forbidden.detail == "codex_queue_forbids_implicit_turn_start"


def test_deliver_one_concurrent_one_shot_and_cancellation(tmp_path) -> None:
    recipient = _codex_recipient()
    started = Event()
    release = Event()
    send_calls = 0

    def handler(method: str, params: dict[str, object]) -> object:
        nonlocal send_calls
        if method == "thread/loaded/list":
            return {"data": ["thread-codex-1"], "nextCursor": None}
        if method == "thread/read":
            return {"thread": {"id": "thread-codex-1", "cwd": "C:/repo", "turns": [{"id": "t-1", "status": "inProgress"}]}}
        if method == "turn/steer":
            send_calls += 1
            started.set()
            release.wait(timeout=2.0)
            return {"turnId": "t-1"}
        raise AssertionError(method)

    client = _FakeRpcClient(handler)
    owner = _verify_authoritative(client, recipient)
    transport = CodexAppServerTransport(owner)

    store = MessageStore(tmp_path)
    msg = store.enqueue("deliver once", [recipient], ttl_seconds=300)
    recipient_id = msg.recipients[0].recipient_id
    dispatcher = SimpleNamespace(home_dir=tmp_path)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(
            deliver_one,
            store,
            dispatcher,
            msg.message_id,
            recipient_id,
            transport,
            revalidate=lambda *_args: None,
        )
        assert started.wait(timeout=2.0)
        second = pool.submit(
            deliver_one,
            store,
            dispatcher,
            msg.message_id,
            recipient_id,
            transport,
            revalidate=lambda *_args: None,
        )
        assert second.result(timeout=2.0) is None
        release.set()
        attempt = first.result(timeout=2.0)

    assert attempt is not None
    assert attempt.outcome is TransportOutcome.DELIVERED
    assert send_calls == 1

    msg2 = store.enqueue("cancel before send", [recipient], ttl_seconds=300)
    r2_id = msg2.recipients[0].recipient_id
    cancelled = store.cancel_message(msg2.message_id)
    assert cancelled.recipients[0].status is DeliveryStatus.CANCELLED
    assert (
        deliver_one(
            store,
            dispatcher,
            msg2.message_id,
            r2_id,
            transport,
            revalidate=lambda *_args: None,
        )
        is None
    )


def test_codex_native_goal_auth_activation_no_cas_status_budget_and_uncertainty() -> None:
    recipient = _codex_recipient()
    goal_state: dict[str, object] | None = None
    fail_next_set = False
    mismatch_next_set = False

    def handler(method: str, params: dict[str, object]) -> object:
        nonlocal goal_state, fail_next_set, mismatch_next_set
        if method == "thread/loaded/list":
            return {"data": ["thread-codex-1"], "nextCursor": None}
        if method == "thread/read":
            return {"thread": {"id": "thread-codex-1", "cwd": "C:/repo", "turns": []}}
        if method == "thread/goal/get":
            return {"goal": goal_state}
        if method == "thread/goal/set":
            if fail_next_set:
                fail_next_set = False
                raise TimeoutError("rpc timeout")
            assert params["origin"] == "user"
            returned_status = "paused" if mismatch_next_set else params["status"]
            returned_budget = 999 if mismatch_next_set else params.get("tokenBudget")
            mismatch_next_set = False
            goal_state = {
                "threadId": params["threadId"],
                "objective": params["objective"],
                "status": returned_status,
                "createdAt": 100,
                "updatedAt": 101,
                "timeUsedSeconds": 0,
                "tokensUsed": 0,
                "tokenBudget": returned_budget,
            }
            return {"goal": goal_state}
        if method == "thread/goal/clear":
            assert params["origin"] == "user"
            goal_state = None
            return {"cleared": True}
        raise AssertionError(method)

    client = _FakeRpcClient(handler)
    owner = _verify_authoritative(client, recipient)
    adapter = CodexNativeGoalAdapter(owner)
    valid_revalidate = lambda _snap: None

    # Requires bound activation + authorization + revalidator.
    with pytest.raises(NativeGoalError, match="dispatcher or revalidate"):
        adapter.set_goal(recipient, objective="Ship A5", authorization=_auth(recipient))

    bad_origin_auth = _auth(recipient, request_id="req-bad-origin", origin="automatic")
    with pytest.raises(NativeGoalError, match="origin='user'"):
        adapter.set_goal(recipient, objective="Ship A5", authorization=bad_origin_auth, revalidate=valid_revalidate)

    wrong_activation_auth = replace(_auth(recipient, request_id="req-bad-act"), activation_id="act-stale")
    with pytest.raises(NativeGoalError, match="activation"):
        adapter.set_goal(recipient, objective="Ship A5", authorization=wrong_activation_auth, revalidate=valid_revalidate)

    def failed_revalidate(_snap: RecipientSnapshot) -> None:
        raise ValueError("activation drifted")

    with pytest.raises(NativeGoalError, match="activation drifted"):
        adapter.set_goal(
            recipient,
            objective="Ship A5",
            authorization=_auth(recipient, request_id="req-reval-fail"),
            revalidate=failed_revalidate,
        )

    # Set initial goal succeeds and validates status + budget.
    created = adapter.set_goal(
        recipient,
        objective="Ship A5",
        authorization=_auth(recipient, request_id="req-create"),
        revalidate=valid_revalidate,
        status="active",
        token_budget=5000,
    )
    assert created.status == "active"
    assert created.goal is not None and created.goal.token_budget == 5000

    # Duplicate active objective denied unless allow_same_objective_continuation=True.
    with pytest.raises(NativeGoalError, match="already exists"):
        adapter.set_goal(
            recipient,
            objective="Ship A5",
            authorization=_auth(recipient, request_id="req-dup"),
            revalidate=valid_revalidate,
        )

    # Non-atomic replacement of a different objective is unavailable (protocol has no CAS).
    with pytest.raises(NativeGoalError, match="CAS"):
        adapter.set_goal(
            recipient,
            objective="Different goal",
            authorization=_auth(recipient, request_id="req-replace"),
            revalidate=valid_revalidate,
        )

    # Clear requires matching precheck and revalidation.
    cleared = adapter.clear_goal(
        recipient,
        authorization=_auth(recipient, request_id="req-clear"),
        revalidate=valid_revalidate,
        expected_objective="Ship A5",
    )
    assert cleared.cleared is True and cleared.status == "none"

    # RPC exception is normalized to uncertain, and blind retries are blocked until reconciled.
    fail_next_set = True
    uncertain_res = adapter.set_goal(
        recipient,
        objective="Retry guarded",
        authorization=_auth(recipient, request_id="req-timeout"),
        revalidate=valid_revalidate,
    )
    assert uncertain_res.status == "unknown"
    assert uncertain_res.uncertain is True

    with pytest.raises(NativeGoalError, match="uncertain"):
        adapter.set_goal(
            recipient,
            objective="Retry guarded",
            authorization=_auth(recipient, request_id="req-blind-retry"),
            revalidate=valid_revalidate,
        )

    reconciled = adapter.reconcile_uncertainty(recipient)
    assert reconciled.status == "none"

    # Status / budget mismatch is detected and triggers uncertainty guard.
    mismatch_next_set = True
    mismatch_res = adapter.set_goal(
        recipient,
        objective="Budget checked",
        authorization=_auth(recipient, request_id="req-mismatch"),
        revalidate=valid_revalidate,
        status="active",
        token_budget=5000,
    )
    assert mismatch_res.mismatch is True
    assert mismatch_res.uncertain is True
    assert mismatch_res.reason == "codex_goal_set_status_mismatch"

    # Plain-objective fallback for providers without native goal RPC.
    fallback = observe_plain_objective_goal_fallback("claude", "claude-sess-1")
    assert fallback.supported is False
    assert fallback.status == "unsupported"


def test_codex_native_goal_budget_mismatch_and_concurrent_read_before_set() -> None:
    recipient = _codex_recipient()
    goal_state: dict[str, object] | None = None
    entered_set = Event()
    release_set = Event()
    set_calls = 0

    def handler(method: str, params: dict[str, object]) -> object:
        nonlocal goal_state, set_calls
        if method == "thread/loaded/list":
            return {"data": ["thread-codex-1"], "nextCursor": None}
        if method == "thread/read":
            return {"thread": {"id": "thread-codex-1", "cwd": "C:/repo", "turns": []}}
        if method == "thread/goal/get":
            return {"goal": goal_state}
        if method == "thread/goal/set":
            set_calls += 1
            entered_set.set()
            release_set.wait(timeout=2.0)
            goal_state = {
                "threadId": params["threadId"],
                "objective": params["objective"],
                "status": params["status"],
                "createdAt": 100,
                "updatedAt": 101,
                "timeUsedSeconds": 0,
                "tokensUsed": 0,
                "tokenBudget": 1234,
            }
            return {"goal": goal_state}
        raise AssertionError(method)

    client = _FakeRpcClient(handler)
    owner = _verify_authoritative(client, recipient)
    adapter = CodexNativeGoalAdapter(owner)
    valid_revalidate = lambda _snap: None

    # Concurrent read-before-set on the same adapter serializes; second caller is blocked.
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(
            adapter.set_goal,
            recipient,
            objective="Concurrent Goal",
            authorization=_auth(recipient, request_id="req-c1"),
            revalidate=valid_revalidate,
            status="active",
            token_budget=1234,
        )
        assert entered_set.wait(timeout=2.0)
        second = pool.submit(
            adapter.set_goal,
            recipient,
            objective="Concurrent Goal",
            authorization=_auth(recipient, request_id="req-c2"),
            revalidate=valid_revalidate,
            status="active",
            token_budget=1234,
        )
        release_set.set()
        assert first.result(timeout=2.0).status == "active"
        with pytest.raises(NativeGoalError, match="already exists"):
            second.result(timeout=2.0)
    assert set_calls == 1

    # Budget mismatch when status matches.
    goal_state = None
    budget_mismatch = adapter.set_goal(
        recipient,
        objective="Budget Mismatch",
        authorization=_auth(recipient, request_id="req-budget"),
        revalidate=valid_revalidate,
        status="active",
        token_budget=9999,
    )
    assert budget_mismatch.mismatch is True
    assert budget_mismatch.uncertain is True
    assert budget_mismatch.reason == "codex_goal_set_budget_mismatch"
