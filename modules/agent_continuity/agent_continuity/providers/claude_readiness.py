"""Isolated Claude Code supervisor, Channels & goal readiness adapters (D5-02.3 / D2-05 / D4-04).

Installed `claude 2.1.337 (Claude Code)` exposes:
- Interactive `--session-id <UUID>` and `--resume <UUID>` CLI baseline.
- Background supervisor commands (`--bg`, `agents [--json] [--cwd] [--all]`,
  `attach`, `logs`, `stop|kill`, `rm`, `respawn`), with no non-interactive
  targeted message `send`/`inject` command.
- No `--channels` or `--dangerously-load-development-channels` CLI flag in
  `claude --help`.

Accordingly, this module:
1. Provides a read-only `claude agents --json` parser/inspector that keeps
   supervisor short IDs distinct from native `--session-id` UUIDs.
2. Keeps `ClaudeChannelTransport` (`MessageTransport`) strictly unsupported /
   queue-only: Channels remain unqualified, caller Booleans cannot establish
   trust/ownership/no-turn guarantees, and simulated acceptance is never
   treated as model-visible delivery.
3. Preserves explicit unsupported native-goal status and operator-mediated
   plain-objective fallback.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

from ..messaging import RecipientSnapshot, TransportOutcome
from ..messaging_transports import DeliveryReceipt, TransportCapability
from ..models import Provider


@dataclass(frozen=True, slots=True)
class ClaudeBackgroundSession:
    """Normalized read-only record from `claude agents --json`."""

    supervisor_id: str
    native_session_id: str | None
    name: str | None
    cwd: str | None
    status: str


class ClaudeSupervisorInspector:
    """Read-only parser for `claude agents --json` supervisor output."""

    supports_noninteractive_inject = False

    def parse_agents_json(
        self,
        raw_json: str,
        *,
        expected_cwd: str | None = None,
    ) -> list[ClaudeBackgroundSession]:
        """Parse `claude agents --json` strictly; reject malformed or duplicate records."""
        try:
            data = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise ValueError("Malformed JSON from claude agents --json.") from exc
        if not isinstance(data, list):
            raise ValueError("claude agents --json output must be a JSON array.")

        sessions: list[ClaudeBackgroundSession] = []
        seen_supervisor_ids: set[str] = set()
        seen_session_ids: set[str] = set()
        for item in data:
            if not isinstance(item, dict):
                raise ValueError("Each claude agents --json entry must be an object.")
            sup_id = item.get("id")
            if not isinstance(sup_id, str) or not sup_id.strip():
                raise ValueError("claude agents --json entry missing non-empty supervisor 'id'.")
            sup_id = sup_id.strip()
            if sup_id in seen_supervisor_ids:
                raise ValueError(f"Duplicate supervisor id {sup_id!r} in claude agents --json.")
            seen_supervisor_ids.add(sup_id)

            raw_sid = item.get("sessionId") or item.get("session_id")
            native_sid = raw_sid.strip() if isinstance(raw_sid, str) and raw_sid.strip() else None
            if native_sid is not None:
                if native_sid in seen_session_ids:
                    raise ValueError(f"Duplicate native sessionId {native_sid!r} in claude agents --json.")
                seen_session_ids.add(native_sid)

            cwd = item.get("cwd") if isinstance(item.get("cwd"), str) else None
            if expected_cwd is not None and cwd != expected_cwd:
                continue
            name = item.get("name") if isinstance(item.get("name"), str) else None
            status = item.get("status") if isinstance(item.get("status"), str) and item["status"].strip() else "unknown"
            sessions.append(
                ClaudeBackgroundSession(
                    supervisor_id=sup_id,
                    native_session_id=native_sid,
                    name=name,
                    cwd=cwd,
                    status=status,
                )
            )
        return sessions


class ClaudeChannelTransport:
    """Explicitly unsupported/queue-only Claude Channels `MessageTransport` stub.

    Claude Channels (`notifications/claude/channel`) are not supported in
    installed `claude 2.1.337` and have no qualified model-visible delivery
    receipt contract. `capability()` therefore always returns `supported=False`
    so `deliver_one` keeps deliveries queued.
    """

    def capability(self, recipient: RecipientSnapshot) -> TransportCapability:
        if recipient.provider != Provider.CLAUDE.value:
            return TransportCapability(False, "provider_is_not_claude")
        return TransportCapability(False, "claude_channels_unsupported")

    def deliver(
        self,
        recipient: RecipientSnapshot,
        body: str,
        *,
        start_idle_turn: bool,
    ) -> DeliveryReceipt:
        del body, start_idle_turn
        cap = self.capability(recipient)
        return DeliveryReceipt(TransportOutcome.FAILED, cap.code)


@dataclass(frozen=True, slots=True)
class ClaudeGoalStatus:
    """Explicit unsupported native goal status for Claude Code."""

    provider: str
    native_session_id: str | None
    slot_workflow_type: str | None
    native_goal_state: Literal["unsupported"]
    goal_api_supported: bool
    reason: str
    detail: str


class ClaudeGoalAdapter:
    """Preserves explicit unsupported native-goal status and plain-objective fallback."""

    provider = Provider.CLAUDE.value

    def read_goal_status(
        self,
        *,
        native_session_id: str | None,
        slot_workflow_type: str | None,
    ) -> ClaudeGoalStatus:
        return ClaudeGoalStatus(
            provider=self.provider,
            native_session_id=native_session_id,
            slot_workflow_type=slot_workflow_type,
            native_goal_state="unsupported",
            goal_api_supported=False,
            reason="claude_native_goal_unsupported",
            detail=(
                "claude 2.1.337 has no verified native /goal automation API; "
                "slot.workflow_type remains metadata only."
            ),
        )

    def plain_objective_fallback(
        self,
        *,
        native_session_id: str | None,
        objective: str,
    ) -> dict[str, Any]:
        if not objective or not objective.strip():
            raise ValueError("Plain-objective fallback requires a non-empty objective.")
        return {
            "provider": self.provider,
            "mode": "plain_objective_fallback",
            "native_goal_activated": False,
            "starts_new_turn": False,
            "operator_mediated": True,
            "widens_permissions": False,
            "target_session_id": native_session_id,
            "objective": objective.strip(),
            "reason": "claude_native_goal_unsupported",
        }
