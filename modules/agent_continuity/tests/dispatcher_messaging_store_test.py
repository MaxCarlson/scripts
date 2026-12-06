"""Durable LLMD messaging inbox state and claim regressions."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agent_continuity.messaging import DeliveryStatus, MessageStore, RecipientSnapshot, TransportOutcome


def _recipient(*, slot_id: str = "slot-1", session_id: str = "thread-1") -> RecipientSnapshot:
    return RecipientSnapshot(
        gui_id="gui-1",
        gui_alias="Research",
        slot_id=slot_id,
        agent_name="builder",
        agent_number=1,
        environment_id="env-windows-1",
        runtime_kind="windows",
        provider="codex",
        native_session_id=session_id,
        terminal_session_id="terminal-1",
        terminal_launch_id="launch-1",
        activation_id="activation-1",
        activation_sequence=1,
        provider_process_pid=1234,
        provider_process_started_ns=1700000000000000000,
        provider_process_precision_ns=0,
        observed_at="2026-12-01T18:00:00.000000Z",
    )


def test_message_survives_store_reopen_with_exact_recipient_snapshot(tmp_path: Path) -> None:
    now = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
    first = MessageStore(tmp_path)
    created = first.enqueue("please inspect the changed tests", [_recipient()], ttl_seconds=300, now=now)

    reopened = MessageStore(tmp_path)
    message = reopened.get_message(created.message_id)

    assert message.body == "please inspect the changed tests"
    assert message.recipients[0].snapshot == _recipient()
    assert message.recipients[0].status is DeliveryStatus.QUEUED
    assert message.expires_at == now + timedelta(seconds=300)
    assert reopened.database_path == tmp_path / "messages.sqlite3"


def test_schema_v1_inbox_migrates_claim_deadline_without_losing_messages(tmp_path: Path) -> None:
    store = MessageStore(tmp_path)
    message = store.enqueue("preserve across schema migration", [_recipient()])
    with sqlite3.connect(store.database_path) as connection:
        connection.execute("ALTER TABLE delivery_attempts DROP COLUMN claim_expires_at")
        connection.execute("UPDATE messaging_metadata SET value = '1' WHERE key = 'schema_version'")

    migrated = MessageStore(tmp_path)

    assert migrated.get_message(message.message_id).body == "preserve across schema migration"
    with sqlite3.connect(store.database_path) as connection:
        version = connection.execute(
            "SELECT value FROM messaging_metadata WHERE key = 'schema_version'"
        ).fetchone()[0]
        columns = {row[1] for row in connection.execute("PRAGMA table_info(delivery_attempts)")}
    assert version == "2"
    assert "claim_expires_at" in columns


def test_idempotency_key_deduplicates_only_identical_request(tmp_path: Path) -> None:
    store = MessageStore(tmp_path)
    first = store.enqueue("review build 7", [_recipient()], idempotency_key="request-17")

    duplicate = store.enqueue("review build 7", [_recipient()], idempotency_key="request-17")

    assert duplicate.message_id == first.message_id
    assert len(store.list_messages()) == 1
    with pytest.raises(ValueError, match="[Ii]dempotency key"):
        store.enqueue("different body", [_recipient()], idempotency_key="request-17")


def test_body_limit_rejects_oversized_text_without_echoing_it(tmp_path: Path) -> None:
    body = "x" * (16 * 1024 + 1)
    with pytest.raises(ValueError) as error:
        MessageStore(tmp_path).enqueue(body, [_recipient()])

    assert "16384" in str(error.value)
    assert body not in str(error.value)


def test_concurrent_claimers_create_exactly_one_delivery_attempt(tmp_path: Path) -> None:
    store = MessageStore(tmp_path)
    message = store.enqueue("deliver once", [_recipient()])
    recipient_id = message.recipients[0].recipient_id

    def claim():
        return MessageStore(tmp_path).claim_recipient(
            message.message_id, recipient_id, expected_snapshot=_recipient()
        )

    with ThreadPoolExecutor(max_workers=12) as pool:
        claims = list(pool.map(lambda _: claim(), range(12)))

    successful = [claim for claim in claims if claim is not None]
    assert len(successful) == 1
    assert len(store.list_attempts(recipient_id)) == 1
    assert store.get_message(message.message_id).recipients[0].status is DeliveryStatus.DELIVERING


def test_provider_boundary_atomically_claims_only_exact_slot_identity(tmp_path: Path) -> None:
    store = MessageStore(tmp_path)
    first = store.enqueue("first", [_recipient(slot_id="slot-1")])
    other = store.enqueue("other", [_recipient(slot_id="slot-2")])

    queued = store.queued_deliveries_for_slot(_recipient(slot_id="slot-1"))

    assert [(item.message_id, item.recipient_id) for item in queued] == [
        (first.message_id, first.recipients[0].recipient_id),
    ]
    assert queued[0].body == "first"
    assert queued[0].claim_id
    assert queued[0].claim_expires_at > datetime.now(UTC)
    assert other.message_id not in {item.message_id for item in queued}
    assert "first" not in repr(queued[0])
    assert store.queued_deliveries_for_slot(_recipient(slot_id="slot-1")) == []
    assert store.claim_recipient(
        queued[0].message_id, queued[0].recipient_id, expected_snapshot=queued[0].snapshot
    ) is None


def test_stale_activation_backlog_does_not_hide_current_recipient_messages(tmp_path: Path) -> None:
    store = MessageStore(tmp_path)
    stale = [
        store.enqueue(
            f"stale-{index}",
            [replace(_recipient(), activation_id=f"old-activation-{index}", activation_sequence=index + 2)],
        )
        for index in range(12)
    ]
    current = store.enqueue("current", [_recipient()])

    deliveries = store.queued_deliveries_for_slot(_recipient(), limit=1)

    assert len(deliveries) == 1
    assert deliveries[0].message_id == current.message_id
    assert all(
        store.get_message(message.message_id).recipients[0].status is DeliveryStatus.QUEUED
        for message in stale
    )


def test_current_message_is_found_after_multiple_stale_candidate_pages(tmp_path: Path) -> None:
    store = MessageStore(tmp_path)
    stale = [
        store.enqueue(
            f"old-activation-{index}",
            [replace(_recipient(), activation_id=f"old-{index}", activation_sequence=index + 2)],
        )
        for index in range(130)
    ]
    current = store.enqueue("eligible after two pages", [_recipient()])

    deliveries = store.queued_deliveries_for_slot(_recipient(), limit=1)

    assert len(deliveries) == 1
    assert deliveries[0].message_id == current.message_id
    assert all(
        store.get_message(message.message_id).recipients[0].status is DeliveryStatus.QUEUED
        for message in stale
    )


def test_concurrent_provider_boundary_queries_create_one_exact_claim(tmp_path: Path) -> None:
    store = MessageStore(tmp_path)
    message = store.enqueue("single boundary claim", [_recipient()])

    def claim():
        return MessageStore(tmp_path).queued_deliveries_for_slot(_recipient())

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(lambda _: claim(), range(12)))

    claims = [delivery for result in results for delivery in result]
    assert len(claims) == 1
    assert claims[0].message_id == message.message_id
    assert claims[0].claim_id
    assert store.get_message(message.message_id).recipients[0].status is DeliveryStatus.DELIVERING


def test_claim_requires_exact_persisted_recipient_snapshot(tmp_path: Path) -> None:
    store = MessageStore(tmp_path)
    message = store.enqueue("identity-bound", [_recipient()])

    assert store.claim_recipient(
        message.message_id,
        message.recipients[0].recipient_id,
        expected_snapshot=_recipient(session_id="stale-thread"),
    ) is None
    assert store.get_message(message.message_id).recipients[0].status is DeliveryStatus.QUEUED


def test_expired_and_cancelled_recipients_cannot_be_claimed(tmp_path: Path) -> None:
    now = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
    store = MessageStore(tmp_path)
    expired = store.enqueue("too late", [_recipient()], ttl_seconds=1, now=now)
    cancelled = store.enqueue("do not deliver", [_recipient(slot_id="slot-2")], now=now)

    assert store.claim_recipient(
        expired.message_id, expired.recipients[0].recipient_id, expected_snapshot=_recipient(),
        now=now + timedelta(seconds=2)
    ) is None
    assert store.get_message(expired.message_id).recipients[0].status is DeliveryStatus.EXPIRED
    store.cancel_message(cancelled.message_id, now=now)
    assert store.claim_recipient(
        cancelled.message_id, cancelled.recipients[0].recipient_id, expected_snapshot=_recipient(slot_id="slot-2")
    ) is None
    assert store.get_message(cancelled.message_id).recipients[0].status is DeliveryStatus.CANCELLED


def test_cancel_of_already_expired_message_records_expiration(tmp_path: Path) -> None:
    store = MessageStore(tmp_path)
    created = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
    message = store.enqueue("expired before cancel", [_recipient()], ttl_seconds=1, now=created)

    result = store.cancel_message(message.message_id, now=created + timedelta(seconds=2))

    assert result.recipients[0].status is DeliveryStatus.EXPIRED


def test_delivery_outcomes_are_attempt_correlated_and_uncertainty_is_terminal(tmp_path: Path) -> None:
    store = MessageStore(tmp_path)
    message = store.enqueue("status boundary", [_recipient()])
    recipient_id = message.recipients[0].recipient_id
    attempt = store.claim_recipient(message.message_id, recipient_id, expected_snapshot=_recipient())
    assert attempt is not None

    finished = store.finish_attempt(
        attempt.attempt_id,
        TransportOutcome.UNCERTAIN,
        detail="response timed out after: status\n boundary",
    )

    assert finished.outcome is TransportOutcome.UNCERTAIN
    assert store.get_message(message.message_id).recipients[0].status is DeliveryStatus.UNCERTAIN
    assert store.claim_recipient(message.message_id, recipient_id, expected_snapshot=_recipient()) is None
    assert len(store.list_attempts(recipient_id)) == 1
    assert store.list_attempts(recipient_id)[0].detail == "transport diagnostic omitted"


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ("secret line\nwith normalized whitespace", "provider echoed secret line with normalized whitespace"),
        ("long-secret-" * 50, "provider echoed " + "long-secret-" * 50),
    ],
)
def test_provider_details_cannot_leak_multiline_or_truncated_message_bodies(
    tmp_path: Path, body: str, detail: str
) -> None:
    store = MessageStore(tmp_path)
    message = store.enqueue(body, [_recipient()])
    recipient = message.recipients[0]
    attempt = store.claim_recipient(
        message.message_id, recipient.recipient_id, expected_snapshot=recipient.snapshot
    )
    assert attempt is not None

    store.finish_attempt(attempt.attempt_id, TransportOutcome.UNCERTAIN, detail=detail)

    saved_detail = store.list_attempts(recipient.recipient_id)[0].detail or ""
    normalized_body = " ".join(body.split())
    assert body not in saved_detail
    assert normalized_body not in saved_detail
    assert saved_detail == "transport diagnostic omitted"


def test_acknowledgement_requires_delivered_attempt_and_provider_evidence(tmp_path: Path) -> None:
    store = MessageStore(tmp_path)
    message = store.enqueue("receipt boundary", [_recipient()])
    recipient = message.recipients[0]
    attempt = store.claim_recipient(message.message_id, recipient.recipient_id, expected_snapshot=_recipient())
    assert attempt is not None

    with pytest.raises(ValueError, match="provider acknowledgement"):
        store.finish_attempt(attempt.attempt_id, TransportOutcome.ACKNOWLEDGED)
    store.finish_attempt(attempt.attempt_id, TransportOutcome.DELIVERED)
    store.acknowledge_recipient(recipient.recipient_id, "native-receipt-42")

    assert store.get_message(message.message_id).recipients[0].status is DeliveryStatus.ACKNOWLEDGED
    assert store.list_attempts(recipient.recipient_id)[0].outcome is TransportOutcome.ACKNOWLEDGED


def test_abandoned_process_claim_recovers_as_uncertain_not_queued(tmp_path: Path) -> None:
    store = MessageStore(tmp_path)
    message = store.enqueue("crash boundary", [_recipient()])
    recipient_id = message.recipients[0].recipient_id
    code = (
        "import os, sys; from agent_continuity.messaging import MessageStore; "
        "s=MessageStore(sys.argv[1]); a=s.claim_recipient(sys.argv[2], sys.argv[3], expected_snapshot=s.get_message(sys.argv[2]).recipients[0].snapshot); "
        "assert a is not None; os._exit(0)"
    )
    child = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path), message.message_id, recipient_id],
        check=False,
        timeout=10,
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
    )
    assert child.returncode == 0, child.stderr

    recovered = MessageStore(tmp_path).recover_abandoned_claims()

    assert len(recovered) == 1
    assert recovered[0].outcome is TransportOutcome.UNCERTAIN
    assert MessageStore(tmp_path).get_message(message.message_id).recipients[0].status is DeliveryStatus.UNCERTAIN


def test_expired_live_claim_recovers_uncertain_without_retry_and_accepts_same_attempt_late_receipt(
    tmp_path: Path,
) -> None:
    created = datetime.now(UTC)
    store = MessageStore(tmp_path)
    message = store.enqueue("late receipt", [_recipient()], ttl_seconds=3600, now=created)
    recipient = message.recipients[0]
    attempt = store.claim_recipient(
        message.message_id, recipient.recipient_id, expected_snapshot=recipient.snapshot, now=created
    )
    assert attempt is not None and attempt.claim_expires_at is not None
    store.cancel_message(message.message_id, now=created + timedelta(seconds=1))
    assert store.get_message(message.message_id).recipients[0].status is DeliveryStatus.DELIVERING

    assert store.recover_abandoned_claims(now=attempt.claim_expires_at - timedelta(seconds=1)) == []
    assert store.get_message(message.message_id).recipients[0].status is DeliveryStatus.DELIVERING

    deadline = attempt.claim_expires_at + timedelta(seconds=1)
    recovered = store.recover_abandoned_claims(now=deadline)

    assert [item.attempt_id for item in recovered] == [attempt.attempt_id]
    assert recovered[0].outcome is TransportOutcome.UNCERTAIN
    assert store.get_message(message.message_id).recipients[0].status is DeliveryStatus.UNCERTAIN
    assert store.claim_recipient(
        message.message_id, recipient.recipient_id, expected_snapshot=recipient.snapshot, now=deadline
    ) is None
    assert store.recover_abandoned_claims(now=deadline + timedelta(seconds=1)) == []
    with pytest.raises(ValueError, match="stale or already finalized"):
        store.finish_attempt(attempt.attempt_id, TransportOutcome.UNCERTAIN, now=deadline + timedelta(seconds=2))

    late = store.finish_attempt(
        attempt.attempt_id, TransportOutcome.DELIVERED, now=deadline + timedelta(seconds=3)
    )
    assert late.outcome is TransportOutcome.DELIVERED
    assert store.get_message(message.message_id).recipients[0].status is DeliveryStatus.DELIVERED
    with pytest.raises(ValueError, match="stale or already finalized"):
        store.finish_attempt(attempt.attempt_id, TransportOutcome.DELIVERED)
    assert len(store.list_attempts(recipient.recipient_id)) == 1


@pytest.mark.parametrize("operation", ["finish", "release"])
def test_claim_cannot_be_finalized_or_released_by_a_different_process_identity(
    tmp_path: Path, operation: str
) -> None:
    store = MessageStore(tmp_path)
    message = store.enqueue("owner-bound claim", [_recipient()])
    recipient = message.recipients[0]
    attempt = store.claim_recipient(message.message_id, recipient.recipient_id, expected_snapshot=recipient.snapshot)
    assert attempt is not None
    with sqlite3.connect(store.database_path) as connection:
        connection.execute(
            "UPDATE delivery_attempts SET owner_pid = ?, owner_start_token = ? WHERE attempt_id = ?",
            (os.getpid() + 10000, "different-process-start-token", attempt.attempt_id),
        )

    with pytest.raises(ValueError, match="claim owner identity mismatch"):
        if operation == "finish":
            store.finish_attempt(attempt.attempt_id, TransportOutcome.DELIVERED)
        else:
            store.release_claim_before_injection(attempt.attempt_id)

    assert store.get_message(message.message_id).recipients[0].status is DeliveryStatus.DELIVERING
    assert store.list_attempts(recipient.recipient_id)[0].outcome is None


def test_late_receipt_from_wrong_process_cannot_overwrite_recovered_uncertainty(tmp_path: Path) -> None:
    store = MessageStore(tmp_path)
    message = store.enqueue("late owner receipt", [_recipient()])
    recipient = message.recipients[0]
    attempt = store.claim_recipient(message.message_id, recipient.recipient_id, expected_snapshot=recipient.snapshot)
    assert attempt is not None and attempt.claim_expires_at is not None
    deadline = attempt.claim_expires_at + timedelta(seconds=1)
    recovered = store.recover_abandoned_claims(now=deadline)
    assert [item.attempt_id for item in recovered] == [attempt.attempt_id]
    with sqlite3.connect(store.database_path) as connection:
        connection.execute(
            "UPDATE delivery_attempts SET owner_pid = ?, owner_start_token = ? WHERE attempt_id = ?",
            (os.getpid() + 10000, "different-process-start-token", attempt.attempt_id),
        )

    with pytest.raises(ValueError, match="claim owner identity mismatch"):
        store.finish_attempt(attempt.attempt_id, TransportOutcome.DELIVERED, now=deadline + timedelta(seconds=1))

    assert store.get_message(message.message_id).recipients[0].status is DeliveryStatus.UNCERTAIN
    assert store.list_attempts(recipient.recipient_id)[0].outcome is TransportOutcome.UNCERTAIN


def test_concurrent_expiry_recovery_and_uncertain_completion_remain_terminal(tmp_path: Path) -> None:
    store = MessageStore(tmp_path)
    message = store.enqueue("concurrent uncertain result", [_recipient()])
    recipient = message.recipients[0]
    attempt = store.claim_recipient(message.message_id, recipient.recipient_id, expected_snapshot=recipient.snapshot)
    assert attempt is not None and attempt.claim_expires_at is not None
    deadline = attempt.claim_expires_at + timedelta(seconds=1)
    barrier = __import__("threading").Barrier(2)

    def recover():
        barrier.wait(timeout=5)
        return MessageStore(tmp_path).recover_abandoned_claims(now=deadline)

    def finish_uncertain():
        barrier.wait(timeout=5)
        try:
            return MessageStore(tmp_path).finish_attempt(
                attempt.attempt_id, TransportOutcome.UNCERTAIN, detail="transport_result_uncertain", now=deadline
            )
        except ValueError as exc:
            if "stale or already finalized" not in str(exc):
                raise
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        recovered_future = pool.submit(recover)
        finish_future = pool.submit(finish_uncertain)
        recovered = recovered_future.result(timeout=10)
        finished = finish_future.result(timeout=10)

    final_store = MessageStore(tmp_path)
    final = final_store.get_message(message.message_id).recipients[0]
    attempts = final_store.list_attempts(recipient.recipient_id)
    assert final.status is DeliveryStatus.UNCERTAIN
    assert len(attempts) == 1
    assert attempts[0].attempt_id == attempt.attempt_id
    assert attempts[0].outcome is TransportOutcome.UNCERTAIN
    assert len(recovered) + int(finished is not None) == 1
    assert final_store.recover_abandoned_claims(now=deadline + timedelta(seconds=2)) == []
    assert final_store.claim_recipient(
        message.message_id, recipient.recipient_id, expected_snapshot=recipient.snapshot, now=deadline
    ) is None


def test_broadcast_recipient_outcomes_remain_independent(tmp_path: Path) -> None:
    store = MessageStore(tmp_path)
    message = store.enqueue(
        "broadcast",
        [_recipient(slot_id="slot-1", session_id="session-1"), _recipient(slot_id="slot-2", session_id="session-2")],
    )
    first, second = message.recipients
    attempt = store.claim_recipient(message.message_id, first.recipient_id, expected_snapshot=first.snapshot)
    assert attempt is not None
    store.finish_attempt(attempt.attempt_id, TransportOutcome.DELIVERED)

    result = store.get_message(message.message_id)
    assert [recipient.status for recipient in result.recipients] == [DeliveryStatus.DELIVERED, DeliveryStatus.QUEUED]
    assert result.recipients[0].snapshot.native_session_id == "session-1"
    assert result.recipients[1].snapshot.native_session_id == "session-2"
