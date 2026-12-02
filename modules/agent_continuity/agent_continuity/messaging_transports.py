"""Injected transports for exact, already-running native sessions.

This module never discovers or starts provider processes. A production adapter
must be handed an owner handle that is already bound to the snapshotted native
session; guarded adapters exercise this contract without provider execution.
"""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from .errors import ContinuityError
from .messaging import (
    DeliveryAttempt,
    MessageStore,
    QueuedDelivery,
    RecipientSnapshot,
    TransportOutcome,
)


@dataclass(frozen=True, slots=True)
class TransportCapability:
    supported: bool
    code: str


@dataclass(frozen=True, slots=True)
class DeliveryReceipt:
    outcome: TransportOutcome
    detail: str | None = None
    acknowledgement_id: str | None = None


class MessageTransport(Protocol):
    def capability(self, recipient: RecipientSnapshot) -> TransportCapability:
        """Report whether this exact session can accept a message now."""

    def deliver(
        self, recipient: RecipientSnapshot, body: str, *, start_idle_turn: bool
    ) -> DeliveryReceipt:
        """Attempt exactly one request; ambiguous transport failures stay uncertain."""


class CodexSessionOwner(Protocol):
    thread_id: str
    turn_id: str | None

    def request(self, method: str, params: dict[str, object]) -> object:
        """Send one request through an already-running owning app-server handle."""


class CodexAppServerTransport:
    """Codex app-server adapter requiring an injected exact existing thread owner."""

    def __init__(self, owner: CodexSessionOwner) -> None:
        self._owner = owner

    def capability(self, recipient: RecipientSnapshot) -> TransportCapability:
        if recipient.provider != "codex":
            return TransportCapability(False, "provider_is_not_codex")
        if getattr(self._owner, "thread_id", None) != recipient.native_session_id:
            return TransportCapability(False, "codex_owner_thread_identity_mismatch")
        if not callable(getattr(self._owner, "request", None)):
            return TransportCapability(False, "codex_owner_request_interface_unavailable")
        return TransportCapability(True, "codex_exact_existing_thread")

    def deliver(
        self, recipient: RecipientSnapshot, body: str, *, start_idle_turn: bool
    ) -> DeliveryReceipt:
        capability = self.capability(recipient)
        if not capability.supported:
            raise ValueError(f"Codex message transport unavailable: {capability.code}.")
        turn_id = getattr(self._owner, "turn_id", None)
        if turn_id:
            method = "turn/steer"
            params: dict[str, object] = {
                "threadId": recipient.native_session_id,
                "expectedTurnId": turn_id,
                "input": [{"type": "text", "text": body}],
            }
        elif start_idle_turn:
            method = "turn/start"
            params = {"threadId": recipient.native_session_id, "input": [{"type": "text", "text": body}]}
        else:
            method = "thread/inject_items"
            params = {
                "threadId": recipient.native_session_id,
                "items": [{
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": body}],
                }],
            }
        response = self._owner.request(method, params)
        if response is None:
            return DeliveryReceipt(TransportOutcome.UNCERTAIN, "codex_server_returned_no_receipt")
        if isinstance(response, dict) and response.get("error"):
            return DeliveryReceipt(TransportOutcome.FAILED, "codex_server_rejected_request")
        if method == "turn/steer":
            if isinstance(response, dict) and response.get("turnId") == turn_id:
                return DeliveryReceipt(TransportOutcome.DELIVERED, "codex_turn_steer_exact_turn_accepted")
            return DeliveryReceipt(TransportOutcome.UNCERTAIN, "codex_turn_steer_acceptance_unverified")
        if method == "turn/start":
            turn = response.get("turn") if isinstance(response, dict) else None
            if isinstance(turn, dict) and isinstance(turn.get("id"), str) and turn["id"].strip():
                return DeliveryReceipt(TransportOutcome.DELIVERED, "codex_turn_start_returned_exact_turn")
            return DeliveryReceipt(TransportOutcome.UNCERTAIN, "codex_turn_start_turn_identity_missing")
        if isinstance(response, dict) and (
            response == {}
            or (
                response.get("accepted") is True
                and response.get("threadId") == recipient.native_session_id
            )
        ):
            return DeliveryReceipt(TransportOutcome.DELIVERED, "codex_injected_items_exact_thread_accepted")
        return DeliveryReceipt(TransportOutcome.UNCERTAIN, "codex_injected_items_acceptance_unverified")


def build_agy_preinvocation_payload(body: str) -> dict[str, object]:
    """Build one AGY PreInvocation response without installing or running a hook.

    This is a schema adapter for Agent #6's future shared-hook integration. It
    does not push to an idle session or claim an inbox item by itself.
    """
    if not isinstance(body, str) or not body.strip():
        raise ValueError("AGY injected message must be non-empty text.")
    return {"injectSteps": [{"userMessage": body}]}


@dataclass(frozen=True, slots=True)
class AgyInjectionResult:
    payload: dict[str, object] = field(repr=False)
    claim_id: str
    delivery: QueuedDelivery = field(repr=False)
    provider_consumption: str = "unconfirmed"


def consume_agy_preinvocation(
    store: MessageStore,
    dispatcher: Any,
    recipient: RecipientSnapshot,
) -> AgyInjectionResult | None:
    """Claim one exact inbox item for AGY and keep delivery explicitly unconfirmed.

    The caller must build ``recipient`` from the current hook invocation and the
    authoritative LLMD activation. Returning an injectSteps payload is not
    provider-consumption evidence, so this consumer records terminal uncertainty
    before exposing the payload and never silently retries it.
    """
    if recipient.provider != "agy":
        raise ValueError("AGY injection requires an exact AGY recipient snapshot.")
    from .dispatcher import _mutation_lock
    from .messaging import revalidate_message_recipient

    with _mutation_lock(dispatcher.home_dir):
        revalidate_message_recipient(dispatcher, recipient)
        deliveries = store.queued_deliveries_for_slot(recipient, limit=1)
        if not deliveries:
            return None
        delivery = deliveries[0]
        try:
            revalidate_message_recipient(dispatcher, recipient)
        except Exception:
            store.release_claim_before_injection(
                delivery.claim_id,
                detail="recipient_identity_changed_before_injection",
            )
            return None
        if datetime.now(UTC) >= delivery.claim_expires_at:
            store.release_claim_before_injection(
                delivery.claim_id,
                detail="claim_expired_before_injection",
            )
            return None
        attempt = store.finish_attempt(
            delivery.claim_id,
            TransportOutcome.UNCERTAIN,
            detail="agy_provider_consumption_unconfirmed",
        )
        if attempt.outcome is not TransportOutcome.UNCERTAIN:
            raise RuntimeError("AGY message claim did not remain explicitly uncertain.")
        return AgyInjectionResult(
            payload=build_agy_preinvocation_payload(delivery.body),
            claim_id=delivery.claim_id,
            delivery=delivery,
        )


@dataclass(frozen=True, slots=True)
class ProviderCapabilityReport:
    provider: str
    existing_session_push: bool
    future_managed_hook_delivery: bool
    code: str
    detail: str


PROVIDER_CAPABILITIES = {
    "codex": ProviderCapabilityReport(
        "codex", True, True, "codex_app_server_owner_required",
        "Only an injected owning app-server handle bound to the exact existing thread is supported; LLMD does not start a competing server.",
    ),
    "agy": ProviderCapabilityReport(
        "agy", False, True, "agy_invocation_boundary_only",
        "Documented injectSteps run at invocation boundaries; there is no qualified direct push to an idle existing session.",
    ),
    "claude": ProviderCapabilityReport(
        "claude", False, True, "claude_channel_prerequisite",
        "Channels require prior session enablement and authentication; existing-session delivery is not qualified.",
    ),
}


@dataclass(frozen=True, slots=True)
class GuardedTransport:
    """Test-only transport that records one deterministic simulated outcome."""

    receipt: DeliveryReceipt
    available: bool = True
    calls: list[tuple[RecipientSnapshot, str, bool]] = field(default_factory=list, compare=False, repr=False)

    def capability(self, recipient: RecipientSnapshot) -> TransportCapability:
        return TransportCapability(self.available, "guarded_simulation" if self.available else "guarded_unavailable")

    def deliver(self, recipient: RecipientSnapshot, body: str, *, start_idle_turn: bool) -> DeliveryReceipt:
        self.calls.append((recipient, body, start_idle_turn))
        return self.receipt


def _recovered_uncertain_attempt(store: MessageStore, attempt: DeliveryAttempt) -> DeliveryAttempt | None:
    """Return only this claim's persisted terminal uncertainty after a recovery race."""
    return next(
        (
            current
            for current in store.list_attempts(attempt.recipient_id)
            if current.attempt_id == attempt.attempt_id and current.outcome is TransportOutcome.UNCERTAIN
        ),
        None,
    )


def _is_stale_claim_error(error: ValueError) -> bool:
    return str(error) in {
        "Delivery attempt is stale or already finalized.",
        "Delivery claim is stale or already finalized.",
    }


def _finish_attempt_or_return_existing_uncertainty(
    store: MessageStore,
    attempt: DeliveryAttempt,
    outcome: TransportOutcome,
    *,
    detail: str | None,
    acknowledgement_id: str | None,
) -> DeliveryAttempt:
    try:
        return store.finish_attempt(
            attempt.attempt_id,
            outcome,
            detail=detail,
            acknowledgement_id=acknowledgement_id,
        )
    except ValueError as exc:
        if not _is_stale_claim_error(exc):
            raise
        recovered = _recovered_uncertain_attempt(store, attempt)
        if recovered is None:
            raise
        return recovered


def deliver_one(
    store: MessageStore,
    dispatcher: Any,
    message_id: str,
    recipient_id: str,
    transport: MessageTransport,
    *,
    revalidate: Any = None,
    start_idle_turn: bool = False,
) -> DeliveryAttempt | None:
    """Validate, claim once and attempt one exact recipient delivery.

    A transport exception after the durable claim is ambiguous and becomes a
    terminal uncertain result. It is never requeued automatically.
    """
    message = store.get_message(message_id, include_body=True)
    recipient = next((item for item in message.recipients if item.recipient_id == recipient_id), None)
    if recipient is None:
        raise KeyError("Message recipient not found.")
    capability = transport.capability(recipient.snapshot)
    if not capability.supported:
        return None

    if revalidate is None:
        from .messaging import revalidate_message_recipient

        revalidate = revalidate_message_recipient
    from .dispatcher import _mutation_lock

    # Every LLMD activation mutation uses this lock. Hold it through snapshot
    # revalidation and the durable claim so a GUI/session switch cannot slip in
    # between validation and claiming. It is released before provider I/O.
    with _mutation_lock(dispatcher.home_dir):
        revalidate(dispatcher, recipient.snapshot)
        attempt = store.claim_recipient(
            message_id, recipient_id, expected_snapshot=recipient.snapshot
        )
        if attempt is not None:
            try:
                revalidate(dispatcher, recipient.snapshot)
                if attempt.claim_expires_at is not None and datetime.now(UTC) >= attempt.claim_expires_at:
                    raise ValueError("delivery claim expired before provider request")
            except Exception:
                try:
                    store.release_claim_before_injection(
                        attempt.attempt_id,
                        detail="recipient_identity_changed_before_injection",
                    )
                except ValueError as exc:
                    if not _is_stale_claim_error(exc):
                        raise
                    recovered = _recovered_uncertain_attempt(store, attempt)
                    if recovered is None:
                        raise
                    return recovered
                return None
    if attempt is None:
        return None
    try:
        receipt = transport.deliver(
            recipient.snapshot, attempt.body or "", start_idle_turn=start_idle_turn
        )
        outcome = TransportOutcome(receipt.outcome)
        detail = receipt.detail
        acknowledgement_id = receipt.acknowledgement_id
    except Exception:
        outcome = TransportOutcome.UNCERTAIN
        detail = "transport_result_uncertain"
        acknowledgement_id = None

    # The message is bound to the snapshotted native session, but a slot may
    # switch while the provider request is in flight. Recheck under the short
    # mutation lock before recording a positive receipt; never hold that lock
    # across provider I/O.
    lock_scope = ExitStack()
    try:
        lock_scope.enter_context(_mutation_lock(dispatcher.home_dir))
    except ContinuityError:
        # If the lock cannot be acquired after provider I/O, no positive
        # receipt is safe; persist uncertainty without inventing revalidation.
        outcome = TransportOutcome.UNCERTAIN
        detail = "recipient_identity_changed_during_injection"
        acknowledgement_id = None
        return _finish_attempt_or_return_existing_uncertainty(
            store,
            attempt,
            outcome,
            detail=detail,
            acknowledgement_id=acknowledgement_id,
        )
    with lock_scope:
        try:
            revalidate(dispatcher, recipient.snapshot)
        except Exception:
            outcome = TransportOutcome.UNCERTAIN
            detail = "recipient_identity_changed_during_injection"
            acknowledgement_id = None
        return _finish_attempt_or_return_existing_uncertainty(
            store,
            attempt,
            outcome,
            detail=detail,
            acknowledgement_id=acknowledgement_id,
        )
