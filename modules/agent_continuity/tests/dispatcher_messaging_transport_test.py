"""Guarded active-session delivery adapters and state-machine regressions."""

from __future__ import annotations

import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Event
from types import SimpleNamespace

import pytest

from agent_continuity.dispatcher import DispatcherService
from agent_continuity.messaging import (
    DeliveryStatus,
    MessageStore,
    RecipientSelection,
    RecipientSnapshot,
    TransportOutcome,
    resolve_message_recipients,
)
from agent_continuity.messaging_transports import (
    CodexAppServerTransport,
    DeliveryReceipt,
    GuardedTransport,
    TransportCapability,
    build_agy_preinvocation_payload,
    consume_agy_preinvocation,
    deliver_one,
)
from agent_continuity.runtime_discovery import EvidenceAvailability, MatchStatus, ProcessIdentity, ProcessLiveness


class _Dispatcher:
    home_dir = None


class _GuardedSession:
    def __init__(self, *, thread_id: str, turn_id: str | None = None):
        self.thread_id = thread_id
        self.turn_id = turn_id
        self.calls: list[tuple[str, dict[str, object]]] = []

    def request(self, method: str, params: dict[str, object]):
        self.calls.append((method, params))
        if method == "turn/steer":
            return {"turnId": params["expectedTurnId"]}
        if method == "turn/start":
            return {"turn": {"id": "turn-new", "status": "inProgress"}}
        return {"accepted": True, "threadId": params["threadId"]}


def _recipient() -> RecipientSnapshot:
    return RecipientSnapshot(
        gui_id="gui-1", gui_alias="Research", slot_id="slot-1", agent_name="builder", agent_number=1,
        environment_id="env-1", runtime_kind="windows", provider="codex", native_session_id="thread-1",
        terminal_session_id="terminal-1", terminal_launch_id="launch-1", provider_process_pid=123,
        provider_process_started_ns=456, provider_process_precision_ns=0,
        activation_id="activation-1", activation_sequence=1,
        observed_at="2026-12-01T18:00:00Z",
    )


def test_codex_idle_session_injects_without_starting_a_turn() -> None:
    session = _GuardedSession(thread_id="thread-1")
    transport = CodexAppServerTransport(session)

    assert transport.capability(_recipient()) == TransportCapability(True, "codex_exact_existing_thread")
    receipt = transport.deliver(_recipient(), "hello", start_idle_turn=False)

    assert receipt.outcome is TransportOutcome.DELIVERED
    assert session.calls[0][0] == "thread/inject_items"
    assert session.calls[0][1]["threadId"] == "thread-1"
    assert session.calls[0][1]["items"][0] == {
        "type": "message", "role": "user", "content": [{"type": "input_text", "text": "hello"}],
    }
    assert "turn/start" not in [method for method, _ in session.calls]


def test_codex_injection_without_exact_acceptance_receipt_is_uncertain() -> None:
    class Ambiguous(_GuardedSession):
        def request(self, method, params):
            self.calls.append((method, params))
            return {"unexpected": "shape"}

    receipt = CodexAppServerTransport(Ambiguous(thread_id="thread-1")).deliver(
        _recipient(), "hello", start_idle_turn=False
    )

    assert receipt.outcome is TransportOutcome.UNCERTAIN


def test_codex_injected_items_accepts_documented_empty_method_result() -> None:
    class EmptyResult(_GuardedSession):
        def request(self, method, params):
            self.calls.append((method, params))
            return {}

    receipt = CodexAppServerTransport(EmptyResult(thread_id="thread-1")).deliver(
        _recipient(), "hello", start_idle_turn=False
    )

    assert receipt.outcome is TransportOutcome.DELIVERED


def test_codex_turn_start_requires_returned_turn_identity() -> None:
    class MissingTurn(_GuardedSession):
        def request(self, method, params):
            self.calls.append((method, params))
            return {"turn": {"status": "inProgress"}}

    receipt = CodexAppServerTransport(MissingTurn(thread_id="thread-1")).deliver(
        _recipient(), "start", start_idle_turn=True
    )

    assert receipt.outcome is TransportOutcome.UNCERTAIN


def test_codex_active_turn_steers_only_the_exact_turn() -> None:
    session = _GuardedSession(thread_id="thread-1", turn_id="turn-7")
    transport = CodexAppServerTransport(session)

    transport.deliver(_recipient(), "continue", start_idle_turn=False)

    assert session.calls[0][0] == "turn/steer"
    assert session.calls[0][1]["expectedTurnId"] == "turn-7"


def test_codex_idle_turn_start_requires_separate_explicit_intent() -> None:
    session = _GuardedSession(thread_id="thread-1")
    transport = CodexAppServerTransport(session)

    transport.deliver(_recipient(), "start requested", start_idle_turn=True)

    assert session.calls[0][0] == "turn/start"


def test_agy_preinvocation_payload_uses_user_message_without_claiming() -> None:
    assert build_agy_preinvocation_payload("operator update") == {
        "injectSteps": [{"userMessage": "operator update"}],
    }
    with pytest.raises(ValueError, match="non-empty"):
        build_agy_preinvocation_payload(" \n ")


def test_agy_consumer_claims_exact_session_but_does_not_claim_provider_consumption(tmp_path, monkeypatch) -> None:
    from agent_continuity import messaging

    recipient = _recipient()
    recipient = replace(recipient, provider="agy")
    store = MessageStore(tmp_path)
    message = store.enqueue("operator update", [recipient])
    monkeypatch.setattr(messaging, "revalidate_message_recipient", lambda *_: None)

    result = consume_agy_preinvocation(store, SimpleNamespace(home_dir=tmp_path), recipient)

    assert result.payload == {"injectSteps": [{"userMessage": "operator update"}]}
    assert result.provider_consumption == "unconfirmed"
    assert result.claim_id
    saved = store.get_message(message.message_id).recipients[0]
    assert saved.status is DeliveryStatus.UNCERTAIN
    assert consume_agy_preinvocation(store, SimpleNamespace(home_dir=tmp_path), recipient) is None


def test_agy_consumer_releases_claim_if_identity_changes_before_payload(tmp_path, monkeypatch) -> None:
    from agent_continuity import messaging

    recipient = replace(_recipient(), provider="agy")
    store = MessageStore(tmp_path)
    message = store.enqueue("operator update", [recipient])
    observations = iter((None, ValueError("association changed")))

    def revalidate(*_args):
        result = next(observations)
        if result:
            raise result

    monkeypatch.setattr(messaging, "revalidate_message_recipient", revalidate)

    assert consume_agy_preinvocation(store, SimpleNamespace(home_dir=tmp_path), recipient) is None
    saved = store.get_message(message.message_id).recipients[0]
    assert saved.status is DeliveryStatus.QUEUED
    assert len(store.list_attempts(saved.recipient_id)) == 1


def test_codex_refuses_mismatched_or_unbound_session_without_request() -> None:
    session = _GuardedSession(thread_id="another-thread")
    transport = CodexAppServerTransport(session)

    with pytest.raises(ValueError, match="owner_thread_identity_mismatch"):
        transport.deliver(_recipient(), "hello", start_idle_turn=False)

    assert not session.calls


def test_uncertain_delivery_is_terminal_and_never_retried(tmp_path) -> None:
    store = MessageStore(tmp_path)
    message = store.enqueue("body", [_recipient()])
    recipient_id = message.recipients[0].recipient_id

    class Uncertain:
        def capability(self, _recipient):
            return TransportCapability(True, "guarded")

        def deliver(self, *_args, **_kwargs):
            raise TimeoutError("uncertain")

    dispatcher = _Dispatcher()
    dispatcher.home_dir = tmp_path
    result = deliver_one(store, dispatcher, message.message_id, recipient_id, Uncertain(), revalidate=lambda *_: None)
    assert result.outcome is TransportOutcome.UNCERTAIN
    assert store.get_message(message.message_id).recipients[0].status is DeliveryStatus.UNCERTAIN
    assert deliver_one(store, dispatcher, message.message_id, recipient_id, Uncertain(), revalidate=lambda *_: None) is None
    assert len(store.list_attempts(recipient_id)) == 1


def test_recovery_during_transport_returns_existing_uncertainty_without_refinalizing(tmp_path) -> None:
    store = MessageStore(tmp_path)
    message = store.enqueue("recover before uncertain return", [_recipient()])
    recipient_id = message.recipients[0].recipient_id
    dispatcher = _Dispatcher()
    dispatcher.home_dir = tmp_path
    finish_calls = 0
    original_finish = store.finish_attempt

    def track_finish(*args, **kwargs):
        nonlocal finish_calls
        finish_calls += 1
        return original_finish(*args, **kwargs)

    store.finish_attempt = track_finish

    class RecoverThenReturnUncertain:
        def __init__(self):
            self.calls = 0

        def capability(self, _recipient):
            return TransportCapability(True, "guarded_recovery_race")

        def deliver(self, *_args, **_kwargs):
            self.calls += 1
            claimed = store.list_attempts(recipient_id)[0]
            assert claimed.claim_expires_at is not None
            with ThreadPoolExecutor(max_workers=1) as pool:
                recovered = pool.submit(
                    store.recover_abandoned_claims,
                    now=claimed.claim_expires_at + timedelta(seconds=1),
                ).result(timeout=5)
            assert len(recovered) == 1
            return DeliveryReceipt(TransportOutcome.UNCERTAIN, "late transport result")

    transport = RecoverThenReturnUncertain()
    attempt = deliver_one(
        store, dispatcher, message.message_id, recipient_id, transport,
        revalidate=lambda *_: None,
    )

    assert attempt is not None and attempt.outcome is TransportOutcome.UNCERTAIN
    assert attempt.detail == "claim_deadline_elapsed"
    assert finish_calls == 1
    assert transport.calls == 1
    assert len(store.list_attempts(recipient_id)) == 1
    assert store.get_message(message.message_id).recipients[0].status is DeliveryStatus.UNCERTAIN
    assert deliver_one(
        store, dispatcher, message.message_id, recipient_id, transport,
        revalidate=lambda *_: None,
    ) is None
    assert transport.calls == 1


def test_recovery_before_injection_is_returned_when_claim_release_loses_race(tmp_path) -> None:
    store = MessageStore(tmp_path)
    message = store.enqueue("recover before injection", [_recipient()])
    recipient_id = message.recipients[0].recipient_id
    dispatcher = _Dispatcher()
    dispatcher.home_dir = tmp_path
    checks = 0
    transport = GuardedTransport(DeliveryReceipt(TransportOutcome.DELIVERED, "guarded_acceptance"))

    def recover_then_reject_second_validation(*_args):
        nonlocal checks
        checks += 1
        if checks == 2:
            claimed = store.list_attempts(recipient_id)[0]
            assert claimed.claim_expires_at is not None
            with ThreadPoolExecutor(max_workers=1) as pool:
                recovered = pool.submit(
                    store.recover_abandoned_claims,
                    now=claimed.claim_expires_at + timedelta(seconds=1),
                ).result(timeout=5)
            assert len(recovered) == 1
            raise ValueError("recipient changed before injection")

    attempt = deliver_one(
        store, dispatcher, message.message_id, recipient_id, transport,
        revalidate=recover_then_reject_second_validation,
    )

    assert attempt is not None and attempt.outcome is TransportOutcome.UNCERTAIN
    assert attempt.detail == "claim_deadline_elapsed"
    assert not transport.calls
    assert len(store.list_attempts(recipient_id)) == 1
    assert store.get_message(message.message_id).recipients[0].status is DeliveryStatus.UNCERTAIN


def test_unrelated_persistence_error_during_finalization_propagates(tmp_path) -> None:
    store = MessageStore(tmp_path)
    message = store.enqueue("preserve persistence failure", [_recipient()])
    recipient_id = message.recipients[0].recipient_id
    dispatcher = _Dispatcher()
    dispatcher.home_dir = tmp_path
    finalization_calls = 0

    def fail_finalization(*_args, **_kwargs):
        nonlocal finalization_calls
        finalization_calls += 1
        raise sqlite3.OperationalError("guarded storage failure")

    store.finish_attempt = fail_finalization
    transport = GuardedTransport(DeliveryReceipt(TransportOutcome.UNCERTAIN, "guarded_uncertainty"))

    with pytest.raises(sqlite3.OperationalError, match="guarded storage failure"):
        deliver_one(
            store, dispatcher, message.message_id, recipient_id, transport,
            revalidate=lambda *_: None,
        )

    assert finalization_calls == 1
    assert len(transport.calls) == 1


def test_unsupported_transport_does_not_claim_or_start_delivery(tmp_path) -> None:
    store = MessageStore(tmp_path)
    message = store.enqueue("body", [_recipient()])
    recipient_id = message.recipients[0].recipient_id

    class Unsupported:
        def capability(self, _recipient):
            return TransportCapability(False, "provider_requires_preconfigured_channel")

    result = deliver_one(store, _Dispatcher(), message.message_id, recipient_id, Unsupported(), revalidate=lambda *_: None)
    assert result is None
    recipient = store.get_message(message.message_id).recipients[0]
    assert recipient.status is DeliveryStatus.QUEUED
    assert recipient.attempt_count == 0


def test_successful_guarded_delivery_records_one_attempt(tmp_path) -> None:
    store = MessageStore(tmp_path)
    message = store.enqueue("body", [_recipient()])
    recipient_id = message.recipients[0].recipient_id
    session = _GuardedSession(thread_id="thread-1")
    dispatcher = _Dispatcher()
    dispatcher.home_dir = tmp_path

    attempt = deliver_one(
        store, dispatcher, message.message_id, recipient_id, CodexAppServerTransport(session),
        revalidate=lambda *_: None,
    )

    assert attempt.outcome is TransportOutcome.DELIVERED
    assert store.get_message(message.message_id).recipients[0].status is DeliveryStatus.DELIVERED
    assert len(store.list_attempts(recipient_id)) == 1


def test_activation_change_during_transport_io_records_uncertain_outcome(tmp_path) -> None:
    store = MessageStore(tmp_path)
    message = store.enqueue("exact-session only", [_recipient()])
    recipient_id = message.recipients[0].recipient_id
    dispatcher = _Dispatcher()
    dispatcher.home_dir = tmp_path
    checks = 0

    def revalidate(*_args):
        nonlocal checks
        checks += 1
        if checks > 2:
            raise ValueError("activation changed during provider I/O")

    transport = GuardedTransport(DeliveryReceipt(TransportOutcome.DELIVERED, "guarded_acceptance"))

    attempt = deliver_one(
        store, dispatcher, message.message_id, recipient_id, transport, revalidate=revalidate,
    )

    assert attempt.outcome is TransportOutcome.UNCERTAIN
    assert checks == 3
    assert len(transport.calls) == 1
    assert store.get_message(message.message_id).recipients[0].status is DeliveryStatus.UNCERTAIN
    assert store.claim_recipient(
        message.message_id, recipient_id, expected_snapshot=transport.calls[0][0]
    ) is None


def test_dispatcher_mutation_lock_is_released_during_transport_io(tmp_path) -> None:
    from agent_continuity.dispatcher import _mutation_lock
    from agent_continuity.errors import ContinuityError

    store = MessageStore(tmp_path)
    message = store.enqueue("bounded guarded delivery", [_recipient()])
    recipient_id = message.recipients[0].recipient_id
    dispatcher = _Dispatcher()
    dispatcher.home_dir = tmp_path
    entered_transport = Event()
    release_transport = Event()

    class BlockingTransport:
        def capability(self, _recipient):
            return TransportCapability(True, "guarded_blocking_test")

        def deliver(self, *_args, **_kwargs):
            entered_transport.set()
            if not release_transport.wait(timeout=5):
                raise TimeoutError("guarded transport test release timed out")
            return DeliveryReceipt(TransportOutcome.DELIVERED, "guarded_acceptance")

    with ThreadPoolExecutor(max_workers=1) as pool:
        delivery = pool.submit(
            deliver_one,
            store,
            dispatcher,
            message.message_id,
            recipient_id,
            BlockingTransport(),
            revalidate=lambda *_args: None,
        )
        assert entered_transport.wait(timeout=5)
        mutation_acquired = False
        try:
            with _mutation_lock(tmp_path, blocking=False):
                mutation_acquired = True
        except ContinuityError:
            pass
        finally:
            release_transport.set()

        attempt = delivery.result(timeout=10)

    assert mutation_acquired, "dispatcher mutation lock remained held during provider I/O"
    assert attempt is not None and attempt.outcome is TransportOutcome.DELIVERED


def test_dispatcher_mutation_lock_is_held_through_receipt_finalization(tmp_path) -> None:
    from agent_continuity.dispatcher import _mutation_lock
    from agent_continuity.errors import ContinuityError

    store = MessageStore(tmp_path)
    message = store.enqueue("revalidate through receipt", [_recipient()])
    recipient_id = message.recipients[0].recipient_id
    dispatcher = _Dispatcher()
    dispatcher.home_dir = tmp_path
    finish_entered = Event()
    release_finish = Event()
    original_finish = store.finish_attempt

    def block_finish_until_checked(*args, **kwargs):
        finish_entered.set()
        if not release_finish.wait(timeout=5):
            raise TimeoutError("guarded finalization test release timed out")
        return original_finish(*args, **kwargs)

    store.finish_attempt = block_finish_until_checked
    transport = GuardedTransport(DeliveryReceipt(TransportOutcome.DELIVERED, "guarded_acceptance"))

    with ThreadPoolExecutor(max_workers=1) as pool:
        delivery = pool.submit(
            deliver_one,
            store,
            dispatcher,
            message.message_id,
            recipient_id,
            transport,
            revalidate=lambda *_args: None,
        )
        assert finish_entered.wait(timeout=5)
        mutation_acquired = False
        try:
            with _mutation_lock(tmp_path, blocking=False):
                mutation_acquired = True
        except ContinuityError:
            pass
        finally:
            release_finish.set()

        attempt = delivery.result(timeout=10)

    assert not mutation_acquired, "dispatcher mutation lock was released before receipt finalization"
    assert attempt is not None and attempt.outcome is TransportOutcome.DELIVERED


def test_end_to_end_guarded_delivery_revalidates_actual_dispatcher_identity(tmp_path) -> None:
    dispatcher = DispatcherService(home_dir=tmp_path)
    dispatcher.create_gui("Research", apply=True)
    dispatcher.create_slot(gui="Research", name="builder", apply=True)
    dispatcher.attach_session(gui="Research", name="builder", provider="codex", session_id="thread-1", apply=True)
    slot = dispatcher.get_slot(gui="Research", name="builder")
    activation = slot["current"]
    terminal_id = str(uuid.uuid4())
    launch_id = "launch-1"
    dispatcher.record_terminal_launch(
        {
            "launch_id": launch_id, "terminal_session_id": terminal_id, "slot_id": slot["slot_id"],
            "slot_name": "builder", "gui_id": slot["gui_id"], "gui_alias": "Research",
            "provider": "codex", "native_session_id": "thread-1",
            "environment_id": activation["environment_id"],
            "launch_started_at": "2026-12-01T17:59:00+00:00", "status": "running",
        }
    )
    observation = SimpleNamespace(
        captured_at=datetime(2026, 12, 1, 18, 0, tzinfo=UTC),
        process_liveness=ProcessLiveness.RUNNING, process_session_match=MatchStatus.EXACT,
        process_availability=EvidenceAvailability.COMPLETE, identity_conflict=False, evidence_conflict=False,
        management=None, processes=(SimpleNamespace(identity=ProcessIdentity(808, 123456, 0)),),
    )
    dispatcher.observe_runtime_sessions = lambda requests: {key: observation for key in requests}
    dispatcher.observe_runtime_session = lambda *_args, **_kwargs: observation
    recipient = resolve_message_recipients(dispatcher, RecipientSelection(gui="Research")).recipients[0]
    store = MessageStore(tmp_path)
    message = store.enqueue("guarded", [recipient])
    recipient_id = message.recipients[0].recipient_id
    transport = GuardedTransport(DeliveryReceipt(TransportOutcome.DELIVERED, "simulated acceptance"))

    attempt = deliver_one(store, dispatcher, message.message_id, recipient_id, transport)

    assert attempt.outcome is TransportOutcome.DELIVERED
    assert len(transport.calls) == 1
    assert transport.calls[0][0] == recipient


def test_end_to_end_stale_activation_selection_fails_before_claim(tmp_path) -> None:
    dispatcher = DispatcherService(home_dir=tmp_path)
    dispatcher.create_gui("Research", apply=True)
    dispatcher.create_slot(gui="Research", name="builder", apply=True)
    dispatcher.attach_session(gui="Research", name="builder", provider="codex", session_id="thread-1", apply=True)
    slot = dispatcher.get_slot(gui="Research", name="builder")
    activation = slot["current"]
    terminal_id = str(uuid.uuid4())
    dispatcher.record_terminal_launch(
        {
            "launch_id": "launch-1", "terminal_session_id": terminal_id, "slot_id": slot["slot_id"],
            "slot_name": "builder", "gui_id": slot["gui_id"], "gui_alias": "Research",
            "provider": "codex", "native_session_id": "thread-1",
            "environment_id": activation["environment_id"],
            "launch_started_at": "2026-12-01T17:59:00+00:00", "status": "running",
        }
    )
    observation = SimpleNamespace(
        captured_at=datetime(2026, 12, 1, 18, 0, tzinfo=UTC),
        process_liveness=ProcessLiveness.RUNNING, process_session_match=MatchStatus.EXACT,
        process_availability=EvidenceAvailability.COMPLETE, identity_conflict=False, evidence_conflict=False,
        management=None, processes=(SimpleNamespace(identity=ProcessIdentity(808, 123456, 0)),),
    )
    dispatcher.observe_runtime_sessions = lambda requests: {key: observation for key in requests}
    dispatcher.observe_runtime_session = lambda *_args, **_kwargs: observation
    recipient = resolve_message_recipients(dispatcher, RecipientSelection(gui="Research")).recipients[0]
    message = MessageStore(tmp_path).enqueue("stale", [recipient])
    target = message.recipients[0]
    dispatcher.attach_session(gui="Research", name="builder", provider="agy", session_id="thread-temporary", apply=True)
    dispatcher.attach_session(gui="Research", name="builder", provider="codex", session_id="thread-1", apply=True)
    transport = GuardedTransport(DeliveryReceipt(TransportOutcome.DELIVERED))

    with pytest.raises(ValueError, match="activation identity"):
        deliver_one(MessageStore(tmp_path), dispatcher, message.message_id, target.recipient_id, transport)

    assert not transport.calls
    assert MessageStore(tmp_path).get_message(message.message_id).recipients[0].status is DeliveryStatus.QUEUED
