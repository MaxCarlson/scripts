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
2. Implements a guarded `ClaudeChannelTransport` (`MessageTransport`) that
   defaults to explicit unsupported/queue-only for `claude 2.1.337`, and
   enforces exact session targeting, allowlist/trust, turn semantics, and
   uncertain-receipt handling against injected fake channel transports.
3. Preserves explicit unsupported native-goal status and plain-objective fallback.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from ..messaging import RecipientSnapshot, TransportOutcome
from ..messaging_transports import DeliveryReceipt, TransportCapability
from ..models import Provider


class ChannelSender(Protocol):
    """Injected fake/guarded transport for qualified Claude Channel events."""

    def send_channel_event(self, payload: dict[str, Any]) -> object:
        """Send one channel notification; return receipt dict or None if unconfirmed."""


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


@dataclass(frozen=True, slots=True)
class ClaudeChannelPreparedState:
    """Explicit readiness & trust state for one prepared Claude session."""

    session_id: str
    channels_flag_supported: bool = False
    channel_enabled_on_session: bool = False
    allowlist_verified: bool = False
    trust_verified: bool = False
    turn_free_guaranteed: bool = False
    channel_server: str | None = None


class ClaudeChannelTransport:
    """Guarded Claude Channels adapter implementing `MessageTransport`.

    By default (`channels_flag_supported=False`, matching installed `claude 2.1.337`),
    `capability()` returns unsupported so `deliver_one` keeps deliveries queued.
    """

    def __init__(
        self,
        prepared: ClaudeChannelPreparedState,
        sender: ChannelSender | None = None,
    ) -> None:
        self._prepared = prepared
        self._sender = sender

    def capability(self, recipient: RecipientSnapshot) -> TransportCapability:
        if recipient.provider != Provider.CLAUDE.value:
            return TransportCapability(False, "provider_is_not_claude")
        if not self._prepared.channels_flag_supported:
            return TransportCapability(False, "claude_channels_flag_unsupported_in_installed_cli")
        if self._prepared.session_id != recipient.native_session_id:
            return TransportCapability(False, "claude_channel_session_identity_mismatch")
        if not self._prepared.channel_enabled_on_session:
            return TransportCapability(False, "claude_channel_not_enabled_on_session")
        if not self._prepared.allowlist_verified:
            return TransportCapability(False, "claude_channel_allowlist_unverified")
        if not self._prepared.trust_verified:
            return TransportCapability(False, "claude_channel_trust_unverified")
        if self._sender is None or not callable(getattr(self._sender, "send_channel_event", None)):
            return TransportCapability(False, "claude_channel_sender_unavailable")
        return TransportCapability(True, "claude_prepared_channel_ready")

    def deliver(
        self,
        recipient: RecipientSnapshot,
        body: str,
        *,
        start_idle_turn: bool,
    ) -> DeliveryReceipt:
        cap = self.capability(recipient)
        if not cap.supported:
            return DeliveryReceipt(TransportOutcome.FAILED, cap.code)
        if not start_idle_turn and not self._prepared.turn_free_guaranteed:
            return DeliveryReceipt(TransportOutcome.FAILED, "claude_channel_cannot_guarantee_no_turn")
        assert self._sender is not None
        payload = {
            "method": "notifications/claude/channel",
            "params": {
                "sessionId": recipient.native_session_id,
                "server": self._prepared.channel_server or "llmd",
                "content": body,
                "startIdleTurn": start_idle_turn,
            },
        }
        response = self._sender.send_channel_event(payload)
        if response is None:
            return DeliveryReceipt(TransportOutcome.UNCERTAIN, "claude_channel_returned_no_receipt")
        if not isinstance(response, dict):
            return DeliveryReceipt(TransportOutcome.UNCERTAIN, "claude_channel_malformed_receipt")
        if response.get("error"):
            return DeliveryReceipt(TransportOutcome.FAILED, "claude_channel_rejected_event")
        ack_id = response.get("acknowledgementId")
        if (
            response.get("accepted") is True
            and response.get("sessionId") == recipient.native_session_id
            and isinstance(ack_id, str)
            and ack_id.strip()
        ):
            return DeliveryReceipt(
                TransportOutcome.DELIVERED,
                "claude_channel_exact_session_accepted",
                acknowledgement_id=ack_id.strip(),
            )
        return DeliveryReceipt(TransportOutcome.UNCERTAIN, "claude_channel_acceptance_unverified")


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
                "claude 2.1.337 has no native /goal facility; "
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
            "widens_permissions": False,
            "target_session_id": native_session_id,
            "objective": objective.strip(),
            "reason": "claude_native_goal_unsupported",
        }
