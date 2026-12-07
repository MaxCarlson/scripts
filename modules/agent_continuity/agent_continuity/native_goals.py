"""Bounded provider-owned native goal observation and lifecycle adapters (D4-04 / A5).

Preserves strict separation between slot.workflow_type, provider-owned native
goal state, task authorization, and completion evidence. LLMD never constructs a
competing goal scheduler or implicitly activates/resumes native goals.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .messaging import RecipientSnapshot
from .messaging_transports import CodexSessionOwner


CODEX_THREAD_GOAL_STATUSES = frozenset(
    {"active", "paused", "blocked", "usageLimited", "budgetLimited", "complete"}
)


class NativeGoalError(RuntimeError):
    """Raised when a native goal operation violates binding, auth, or protocol contracts."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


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

    def observe_goal(
        self,
        recipient: RecipientSnapshot,
        *,
        expected_objective: str | None = None,
        compacted: bool = False,
    ) -> NativeGoalResult:
        """Read-only `thread/goal/get` with mismatch and post-compaction checks."""
        self._validate_owner(recipient)
        response = self._owner.request("thread/goal/get", {"threadId": recipient.native_session_id})
        if not isinstance(response, dict) or response.get("error") or "goal" not in response:
            return NativeGoalResult(
                provider="codex",
                native_session_id=recipient.native_session_id,
                supported=True,
                status="unknown",
                reason="codex_goal_get_malformed_or_failed",
                mismatch=bool(expected_objective or compacted),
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

    def set_goal(
        self,
        recipient: RecipientSnapshot,
        *,
        objective: str,
        status: str = "active",
        token_budget: int | None = None,
        authorized: bool = False,
        origin: str = "user",
        replace_existing: bool = False,
        allow_same_objective_continuation: bool = False,
    ) -> NativeGoalResult:
        """Explicitly activate, update, or replace a provider-owned Codex thread goal."""
        self._validate_owner(recipient)
        if not authorized or origin != "user":
            raise NativeGoalError(
                "native_goal_authorization_required",
                "Setting a Codex native goal requires explicit user authorization and origin='user'.",
            )
        if not isinstance(objective, str) or not objective.strip():
            raise NativeGoalError("native_goal_invalid_objective", "Objective must be a non-empty string.")
        if status not in CODEX_THREAD_GOAL_STATUSES:
            raise NativeGoalError("native_goal_invalid_status", f"Unsupported Codex ThreadGoalStatus: {status!r}.")
        if token_budget is not None and (isinstance(token_budget, bool) or not isinstance(token_budget, int) or token_budget < 1):
            raise NativeGoalError("native_goal_invalid_budget", "token_budget must be a positive integer.")

        current = self.observe_goal(recipient)
        if current.status == "unknown":
            raise NativeGoalError("codex_goal_precheck_uncertain", f"Cannot mutate goal while current state is uncertain ({current.reason}).")
        if current.goal is not None:
            if current.goal.objective == objective:
                if current.goal.status == "active" and status == "active" and not allow_same_objective_continuation:
                    raise NativeGoalError(
                        "duplicate_active_goal_objective",
                        "An active native goal with this exact objective already exists on the thread.",
                    )
            elif not replace_existing:
                raise NativeGoalError(
                    "existing_goal_requires_replace_flag",
                    "Thread already has a different native goal; pass replace_existing=True to replace it.",
                )

        params: dict[str, Any] = {
            "threadId": recipient.native_session_id,
            "objective": objective,
            "status": status,
            "origin": "user",
        }
        if token_budget is not None:
            params["tokenBudget"] = token_budget
        response = self._owner.request("thread/goal/set", params)
        if not isinstance(response, dict) or response.get("error") or "goal" not in response:
            return NativeGoalResult(
                provider="codex",
                native_session_id=recipient.native_session_id,
                supported=True,
                status="unknown",
                reason="codex_goal_set_uncertain_or_rejected",
            )
        try:
            goal = _parse_thread_goal(response["goal"], expected_thread_id=recipient.native_session_id)
        except NativeGoalError as exc:
            return NativeGoalResult(
                provider="codex",
                native_session_id=recipient.native_session_id,
                supported=True,
                status="unknown",
                reason=exc.code,
                mismatch=True,
            )
        if goal.objective != objective:
            return NativeGoalResult(
                provider="codex",
                native_session_id=recipient.native_session_id,
                supported=True,
                status=goal.status,
                reason="codex_goal_set_objective_mismatch",
                goal=goal,
                mismatch=True,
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
        authorized: bool = False,
        origin: str = "user",
    ) -> NativeGoalResult:
        """Explicitly clear/cancel a provider-owned Codex thread goal."""
        self._validate_owner(recipient)
        if not authorized or origin != "user":
            raise NativeGoalError(
                "native_goal_authorization_required",
                "Clearing a Codex native goal requires explicit user authorization and origin='user'.",
            )
        response = self._owner.request(
            "thread/goal/clear",
            {"threadId": recipient.native_session_id, "origin": "user"},
        )
        if not isinstance(response, dict) or response.get("error") or not isinstance(response.get("cleared"), bool):
            return NativeGoalResult(
                provider="codex",
                native_session_id=recipient.native_session_id,
                supported=True,
                status="unknown",
                reason="codex_goal_clear_uncertain_or_rejected",
            )
        cleared = response["cleared"]
        return NativeGoalResult(
            provider="codex",
            native_session_id=recipient.native_session_id,
            supported=True,
            status="none" if cleared else "unknown",
            reason="codex_goal_cleared" if cleared else "codex_goal_not_cleared",
            cleared=cleared,
        )
