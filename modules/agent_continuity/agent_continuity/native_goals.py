"""Bounded provider-owned native goal observation and lifecycle adapters (D4-04 / A5).

Preserves strict separation between slot.workflow_type, provider-owned native
goal state, task authorization, and completion evidence. LLMD never constructs a
competing goal scheduler or implicitly activates/resumes native goals.

Codex App Server 0.174.0 `thread/goal/set` and `thread/goal/clear` schemas
provide no CAS/precondition parameters (`ThreadGoalSetParams`,
`ThreadGoalClearParams`). Non-atomic provider-side replacement of a different
active/existing goal is therefore kept unavailable.
"""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from threading import RLock
from typing import Any, Callable

from .messaging import RecipientSnapshot
from .messaging_transports import (
    CodexOwnerVerificationError,
    CodexSessionOwner,
    CodexVerifiedOwner,
)


CODEX_THREAD_GOAL_STATUSES = frozenset(
    {"active", "paused", "blocked", "usageLimited", "budgetLimited", "complete"}
)


class NativeGoalError(RuntimeError):
    """Raised when a native goal operation violates binding, auth, or protocol contracts."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class NativeGoalAuthorization:
    """Explicit user authorization bound to an exact LLMD slot/activation/session."""

    slot_id: str
    activation_id: str
    activation_sequence: int
    native_session_id: str
    authorized_by: str
    request_id: str
    origin: str = "user"

    def validate_for(self, recipient: RecipientSnapshot) -> None:
        if self.origin != "user":
            raise NativeGoalError(
                "native_goal_authorization_required",
                "Codex native goal mutation requires origin='user'.",
            )
        if not isinstance(self.authorized_by, str) or not self.authorized_by.strip():
            raise NativeGoalError(
                "native_goal_authorization_required",
                "Codex native goal mutation requires non-empty authorized_by.",
            )
        if not isinstance(self.request_id, str) or not self.request_id.strip():
            raise NativeGoalError(
                "native_goal_authorization_required",
                "Codex native goal mutation requires non-empty request_id.",
            )
        if recipient.activation_id is None or recipient.activation_sequence is None:
            raise NativeGoalError(
                "native_goal_activation_missing",
                "Recipient snapshot is missing activation identity.",
            )
        if (
            self.slot_id != recipient.slot_id
            or self.activation_id != recipient.activation_id
            or self.activation_sequence != recipient.activation_sequence
            or self.native_session_id != recipient.native_session_id
        ):
            raise NativeGoalError(
                "native_goal_authorization_binding_mismatch",
                "Authorization does not match recipient slot, activation, or native session.",
            )


@dataclass(frozen=True, slots=True)
class NativeGoalSnapshot:
    thread_id: str
    objective: str
    status: str
    created_at: int
    updated_at: int
    time_used_seconds: int
    tokens_used: int
    token_budget: int | None = None


@dataclass(frozen=True, slots=True)
class NativeGoalResult:
    provider: str
    native_session_id: str
    supported: bool
    status: str
    reason: str
    goal: NativeGoalSnapshot | None = None
    mismatch: bool = False
    cleared: bool | None = None
    uncertain: bool = False


def observe_plain_objective_goal_fallback(
    provider: str,
    native_session_id: str,
) -> NativeGoalResult:
    """Explicit unsupported/plain-objective fallback for providers without native goal RPC."""
    return NativeGoalResult(
        provider=provider,
        native_session_id=native_session_id,
        supported=False,
        status="unsupported",
        reason="native_goal_unsupported_plain_objective_fallback",
    )


def _parse_thread_goal(raw: object, *, expected_thread_id: str) -> NativeGoalSnapshot:
    if not isinstance(raw, dict):
        raise NativeGoalError("codex_goal_malformed", "Codex ThreadGoal payload must be an object.")
    thread_id = raw.get("threadId")
    objective = raw.get("objective")
    status = raw.get("status")
    created_at = raw.get("createdAt")
    updated_at = raw.get("updatedAt")
    time_used = raw.get("timeUsedSeconds")
    tokens_used = raw.get("tokensUsed")
    token_budget = raw.get("tokenBudget")

    if thread_id != expected_thread_id:
        raise NativeGoalError(
            "codex_goal_thread_mismatch",
            f"Codex ThreadGoal returned mismatched threadId {thread_id!r} (expected {expected_thread_id!r}).",
        )
    if not isinstance(objective, str) or not objective.strip():
        raise NativeGoalError("codex_goal_malformed", "Codex ThreadGoal missing non-empty objective.")
    if not isinstance(status, str) or status not in CODEX_THREAD_GOAL_STATUSES:
        raise NativeGoalError("codex_goal_malformed", f"Codex ThreadGoal returned unsupported status {status!r}.")
    for field_name, value in (
        ("createdAt", created_at),
        ("updatedAt", updated_at),
        ("timeUsedSeconds", time_used),
        ("tokensUsed", tokens_used),
    ):
        if isinstance(value, bool) or not isinstance(value, int):
            raise NativeGoalError("codex_goal_malformed", f"Codex ThreadGoal field {field_name} must be an integer.")
    if token_budget is not None and (isinstance(token_budget, bool) or not isinstance(token_budget, int)):
        raise NativeGoalError("codex_goal_malformed", "Codex ThreadGoal field tokenBudget must be an integer or null.")

    return NativeGoalSnapshot(
        thread_id=thread_id,
        objective=objective,
        status=status,
        created_at=created_at,
        updated_at=updated_at,
        time_used_seconds=time_used,
        tokens_used=tokens_used,
        token_budget=token_budget,
    )


class CodexNativeGoalAdapter:
    """Bounded adapter for Codex 0.174.0 `thread/goal/{get,set,clear}` RPCs."""

    def __init__(self, owner: CodexSessionOwner) -> None:
        self._owner = owner
        self._lock = RLock()
        self._used_request_ids: set[str] = set()
        self._uncertain_keys: set[tuple[str, str]] = set()

    def _validate_owner(self, recipient: RecipientSnapshot) -> None:
        if recipient.provider != "codex":
            raise NativeGoalError("provider_is_not_codex", "Codex native goal adapter requires a codex recipient.")
        if getattr(self._owner, "thread_id", None) != recipient.native_session_id:
            raise NativeGoalError(
                "codex_owner_thread_identity_mismatch",
                "Codex native goal owner thread_id does not match recipient native_session_id.",
            )
        if not callable(getattr(self._owner, "request", None)):
            raise NativeGoalError(
                "codex_owner_request_interface_unavailable",
                "Codex native goal owner has no request() method.",
            )
        if (
            isinstance(self._owner, CodexVerifiedOwner)
            or hasattr(self._owner, "authoritative_owner_verified")
        ):
            if getattr(self._owner, "authoritative_owner_verified", False) is not True:
                raise NativeGoalError(
                    "codex_authoritative_owner_unverified",
                    "Codex native goal owner does not have authoritative runtime/activation verification.",
                )
            expected_binding = (
                recipient.environment_id,
                recipient.runtime_kind,
                recipient.provider_process_pid,
                recipient.activation_id,
                recipient.activation_sequence,
            )
            owner_binding = (
                getattr(self._owner, "environment_id", None),
                getattr(self._owner, "runtime_kind", None),
                getattr(self._owner, "provider_process_pid", None),
                getattr(self._owner, "activation_id", None),
                getattr(self._owner, "activation_sequence", None),
            )
            if owner_binding != expected_binding:
                raise NativeGoalError(
                    "codex_owner_binding_mismatch",
                    "Codex native goal owner binding does not match recipient snapshot.",
                )

    def _revalidate_activation(
        self,
        recipient: RecipientSnapshot,
        *,
        dispatcher: Any = None,
        revalidate: Callable[[RecipientSnapshot], None] | None = None,
    ) -> None:
        if revalidate is not None:
            try:
                revalidate(recipient)
            except NativeGoalError:
                raise
            except Exception as exc:
                raise NativeGoalError("native_goal_activation_revalidation_failed", str(exc)) from exc
            return
        if dispatcher is not None:
            from .messaging import revalidate_message_recipient

            try:
                revalidate_message_recipient(dispatcher, recipient)
            except Exception as exc:
                raise NativeGoalError("native_goal_activation_revalidation_failed", str(exc)) from exc
            return
        raise NativeGoalError(
            "native_goal_activation_revalidator_required",
            "Goal mutation requires dispatcher or revalidate callback bound to current activation.",
        )

    def _enter_mutation_locks(self, stack: ExitStack, dispatcher: Any) -> None:
        stack.enter_context(self._lock)
        if dispatcher is not None and hasattr(dispatcher, "home_dir"):
            from .dispatcher import _mutation_lock

            stack.enter_context(_mutation_lock(dispatcher.home_dir))

    def observe_goal(
        self,
        recipient: RecipientSnapshot,
        *,
        expected_objective: str | None = None,
        compacted: bool = False,
    ) -> NativeGoalResult:
        """Read-only `thread/goal/get` with mismatch and post-compaction checks."""
        self._validate_owner(recipient)
        try:
            response = self._owner.request("thread/goal/get", {"threadId": recipient.native_session_id})
        except Exception:
            return NativeGoalResult(
                provider="codex",
                native_session_id=recipient.native_session_id,
                supported=True,
                status="unknown",
                reason="codex_goal_get_rpc_exception_uncertain",
                mismatch=bool(expected_objective or compacted),
                uncertain=True,
            )
        if not isinstance(response, dict) or response.get("error") or "goal" not in response:
            return NativeGoalResult(
                provider="codex",
                native_session_id=recipient.native_session_id,
                supported=True,
                status="unknown",
                reason="codex_goal_get_malformed_or_failed",
                mismatch=bool(expected_objective or compacted),
                uncertain=True,
            )
        raw_goal = response.get("goal")
        if raw_goal is None:
            if compacted and expected_objective is not None:
                return NativeGoalResult(
                    provider="codex",
                    native_session_id=recipient.native_session_id,
                    supported=True,
                    status="none",
                    reason="compaction_goal_missing_after_compaction",
                    mismatch=True,
                )
            if expected_objective is not None:
                return NativeGoalResult(
                    provider="codex",
                    native_session_id=recipient.native_session_id,
                    supported=True,
                    status="none",
                    reason="expected_goal_missing",
                    mismatch=True,
                )
            return NativeGoalResult(
                provider="codex",
                native_session_id=recipient.native_session_id,
                supported=True,
                status="none",
                reason="codex_goal_not_set",
            )
        try:
            goal = _parse_thread_goal(raw_goal, expected_thread_id=recipient.native_session_id)
        except NativeGoalError as exc:
            return NativeGoalResult(
                provider="codex",
                native_session_id=recipient.native_session_id,
                supported=True,
                status="unknown",
                reason=exc.code,
                mismatch=True,
                uncertain=True,
            )
        if expected_objective is not None and goal.objective != expected_objective:
            reason = "compaction_goal_mismatch" if compacted else "goal_objective_mismatch"
            return NativeGoalResult(
                provider="codex",
                native_session_id=recipient.native_session_id,
                supported=True,
                status=goal.status,
                reason=reason,
                goal=goal,
                mismatch=True,
            )
        return NativeGoalResult(
            provider="codex",
            native_session_id=recipient.native_session_id,
            supported=True,
            status=goal.status,
            reason="codex_goal_observed",
            goal=goal,
        )

    def reconcile_uncertainty(self, recipient: RecipientSnapshot) -> NativeGoalResult:
        """Explicitly re-observe provider state before allowing further mutations after uncertainty."""
        with self._lock:
            result = self.observe_goal(recipient)
            if not result.uncertain and result.status != "unknown" and recipient.activation_id is not None:
                self._uncertain_keys.discard((recipient.activation_id, recipient.native_session_id))
            return result

    def set_goal(
        self,
        recipient: RecipientSnapshot,
        *,
        objective: str,
        authorization: NativeGoalAuthorization,
        dispatcher: Any = None,
        revalidate: Callable[[RecipientSnapshot], None] | None = None,
        status: str = "active",
        token_budget: int | None = None,
        allow_same_objective_continuation: bool = False,
    ) -> NativeGoalResult:
        """Explicitly activate or continue a provider-owned Codex thread goal."""
        self._validate_owner(recipient)
        authorization.validate_for(recipient)
        if not isinstance(objective, str) or not objective.strip():
            raise NativeGoalError("native_goal_invalid_objective", "Objective must be a non-empty string.")
        if status not in CODEX_THREAD_GOAL_STATUSES:
            raise NativeGoalError("native_goal_invalid_status", f"Unsupported Codex ThreadGoalStatus: {status!r}.")
        if token_budget is not None and (isinstance(token_budget, bool) or not isinstance(token_budget, int) or token_budget < 1):
            raise NativeGoalError("native_goal_invalid_budget", "token_budget must be a positive integer.")

        assert recipient.activation_id is not None
        uncertain_key = (recipient.activation_id, recipient.native_session_id)

        with ExitStack() as stack:
            self._enter_mutation_locks(stack, dispatcher)
            if uncertain_key in self._uncertain_keys:
                raise NativeGoalError(
                    "codex_goal_blind_retry_blocked",
                    "Previous native goal mutation outcome is uncertain; reconcile state before retrying.",
                )
            if authorization.request_id in self._used_request_ids:
                raise NativeGoalError(
                    "codex_goal_duplicate_request_id",
                    f"Goal mutation request_id {authorization.request_id!r} was already used.",
                )
            self._revalidate_activation(recipient, dispatcher=dispatcher, revalidate=revalidate)

            current = self.observe_goal(recipient)
            if current.uncertain or current.status == "unknown":
                raise NativeGoalError(
                    "codex_goal_precheck_uncertain",
                    f"Cannot mutate goal while current state is uncertain ({current.reason}).",
                )
            if current.goal is not None:
                if current.goal.objective == objective:
                    if current.goal.status == "active" and status == "active" and not allow_same_objective_continuation:
                        raise NativeGoalError(
                            "duplicate_active_goal_objective",
                            "An active native goal with this exact objective already exists on the thread.",
                        )
                else:
                    raise NativeGoalError(
                        "codex_goal_replace_unavailable_without_cas",
                        "Codex thread/goal/set lacks provider-side CAS/precondition guarantees; non-atomic goal replacement is disabled.",
                    )

            # Re-verify activation and execution-boundary owner right before RPC.
            self._revalidate_activation(recipient, dispatcher=dispatcher, revalidate=revalidate)
            revalidator = getattr(self._owner, "revalidate_execution_boundary", None)
            if callable(revalidator):
                try:
                    revalidator(recipient, require_direct_input=False)
                except CodexOwnerVerificationError as exc:
                    raise NativeGoalError(exc.code, str(exc)) from exc

            self._used_request_ids.add(authorization.request_id)
            params: dict[str, Any] = {
                "threadId": recipient.native_session_id,
                "objective": objective,
                "status": status,
                "origin": "user",
            }
            if token_budget is not None:
                params["tokenBudget"] = token_budget
            try:
                response = self._owner.request("thread/goal/set", params)
            except Exception:
                self._uncertain_keys.add(uncertain_key)
                return NativeGoalResult(
                    provider="codex",
                    native_session_id=recipient.native_session_id,
                    supported=True,
                    status="unknown",
                    reason="codex_goal_set_rpc_exception_uncertain",
                    uncertain=True,
                )

            if not isinstance(response, dict) or response.get("error") or "goal" not in response:
                is_rejected = isinstance(response, dict) and bool(response.get("error"))
                if not is_rejected:
                    self._uncertain_keys.add(uncertain_key)
                return NativeGoalResult(
                    provider="codex",
                    native_session_id=recipient.native_session_id,
                    supported=True,
                    status="unknown",
                    reason="codex_goal_set_rejected" if is_rejected else "codex_goal_set_uncertain",
                    uncertain=not is_rejected,
                )
            try:
                goal = _parse_thread_goal(response["goal"], expected_thread_id=recipient.native_session_id)
            except NativeGoalError as exc:
                self._uncertain_keys.add(uncertain_key)
                return NativeGoalResult(
                    provider="codex",
                    native_session_id=recipient.native_session_id,
                    supported=True,
                    status="unknown",
                    reason=exc.code,
                    mismatch=True,
                    uncertain=True,
                )
            if goal.objective != objective:
                self._uncertain_keys.add(uncertain_key)
                return NativeGoalResult(
                    provider="codex",
                    native_session_id=recipient.native_session_id,
                    supported=True,
                    status=goal.status,
                    reason="codex_goal_set_objective_mismatch",
                    goal=goal,
                    mismatch=True,
                    uncertain=True,
                )
            if goal.status != status:
                self._uncertain_keys.add(uncertain_key)
                return NativeGoalResult(
                    provider="codex",
                    native_session_id=recipient.native_session_id,
                    supported=True,
                    status=goal.status,
                    reason="codex_goal_set_status_mismatch",
                    goal=goal,
                    mismatch=True,
                    uncertain=True,
                )
            if token_budget is not None and goal.token_budget != token_budget:
                self._uncertain_keys.add(uncertain_key)
                return NativeGoalResult(
                    provider="codex",
                    native_session_id=recipient.native_session_id,
                    supported=True,
                    status=goal.status,
                    reason="codex_goal_set_budget_mismatch",
                    goal=goal,
                    mismatch=True,
                    uncertain=True,
                )
            return NativeGoalResult(
                provider="codex",
                native_session_id=recipient.native_session_id,
                supported=True,
                status=goal.status,
                reason="codex_goal_set_accepted",
                goal=goal,
            )

    def clear_goal(
        self,
        recipient: RecipientSnapshot,
        *,
        authorization: NativeGoalAuthorization,
        dispatcher: Any = None,
        revalidate: Callable[[RecipientSnapshot], None] | None = None,
        expected_objective: str | None = None,
    ) -> NativeGoalResult:
        """Explicitly clear/cancel a provider-owned Codex thread goal."""
        self._validate_owner(recipient)
        authorization.validate_for(recipient)
        assert recipient.activation_id is not None
        uncertain_key = (recipient.activation_id, recipient.native_session_id)

        with ExitStack() as stack:
            self._enter_mutation_locks(stack, dispatcher)
            if uncertain_key in self._uncertain_keys:
                raise NativeGoalError(
                    "codex_goal_blind_retry_blocked",
                    "Previous native goal mutation outcome is uncertain; reconcile state before retrying.",
                )
            if authorization.request_id in self._used_request_ids:
                raise NativeGoalError(
                    "codex_goal_duplicate_request_id",
                    f"Goal mutation request_id {authorization.request_id!r} was already used.",
                )
            self._revalidate_activation(recipient, dispatcher=dispatcher, revalidate=revalidate)

            current = self.observe_goal(recipient, expected_objective=expected_objective)
            if current.uncertain or current.status == "unknown":
                raise NativeGoalError(
                    "codex_goal_precheck_uncertain",
                    f"Cannot clear goal while current state is uncertain ({current.reason}).",
                )
            if current.goal is None:
                raise NativeGoalError(
                    "codex_goal_not_set",
                    "No native goal is currently set on the target thread.",
                )
            if current.mismatch:
                raise NativeGoalError(
                    current.reason,
                    "Current thread goal objective does not match expected_objective.",
                )

            revalidator = getattr(self._owner, "revalidate_execution_boundary", None)
            if callable(revalidator):
                try:
                    revalidator(recipient, require_direct_input=False)
                except CodexOwnerVerificationError as exc:
                    raise NativeGoalError(exc.code, str(exc)) from exc

            self._used_request_ids.add(authorization.request_id)
            try:
                response = self._owner.request(
                    "thread/goal/clear",
                    {"threadId": recipient.native_session_id, "origin": "user"},
                )
            except Exception:
                self._uncertain_keys.add(uncertain_key)
                return NativeGoalResult(
                    provider="codex",
                    native_session_id=recipient.native_session_id,
                    supported=True,
                    status="unknown",
                    reason="codex_goal_clear_rpc_exception_uncertain",
                    uncertain=True,
                )

            if not isinstance(response, dict) or response.get("error") or not isinstance(response.get("cleared"), bool):
                is_rejected = isinstance(response, dict) and bool(response.get("error"))
                if not is_rejected:
                    self._uncertain_keys.add(uncertain_key)
                return NativeGoalResult(
                    provider="codex",
                    native_session_id=recipient.native_session_id,
                    supported=True,
                    status="unknown",
                    reason="codex_goal_clear_rejected" if is_rejected else "codex_goal_clear_uncertain",
                    uncertain=not is_rejected,
                )
            cleared = response["cleared"]
            if not cleared:
                self._uncertain_keys.add(uncertain_key)
            return NativeGoalResult(
                provider="codex",
                native_session_id=recipient.native_session_id,
                supported=True,
                status="none" if cleared else "unknown",
                reason="codex_goal_cleared" if cleared else "codex_goal_not_cleared",
                cleared=cleared,
                uncertain=not cleared,
            )
