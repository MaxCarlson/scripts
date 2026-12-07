"""Isolated Antigravity (AGY) ACP & /goal readiness adapters (D5-02.2 / D4-04).

This module provides offline-qualified, deterministic adapters for:
1. AGY ACP (`agy acp --stdio`) capability & session-ownership verification
   using an injected JSON-RPC transport (no live provider execution).
2. AGY interactive `/goal` capability & read-only status boundary, keeping
   `slot.workflow_type`, native `/goal` state, task authorization, and
   completion evidence strictly distinct without building a competing goal engine.

PreInvocation hook messaging (`agy_messaging_hook.py` / `consume_agy_preinvocation`)
remains the only qualified AGY message-delivery surface; no idle-session push
is assumed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from ..models import Provider

GoalState = Literal["active", "completed", "cancelled", "unknown", "unsupported"]

_AGY_GOAL_CLI_SUPPORTED = False
_AGY_IDLE_PUSH_SUPPORTED = False


class AcpJsonRpcTransport(Protocol):
    """Injected stdio JSON-RPC transport for offline ACP qualification."""

    def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Execute one JSON-RPC request and return its result object."""


@dataclass(frozen=True, slots=True)
class AgyAcpCapabilities:
    """Normalized ACP capabilities advertised by an AGY `initialize` response."""

    protocol_version: int
    agent_version: str | None
    load_session: bool
    resume_session: bool
    additional_directories: bool
    idle_push_supported: bool = _AGY_IDLE_PUSH_SUPPORTED
    goal_rpc_supported: bool = _AGY_GOAL_CLI_SUPPORTED


@dataclass(frozen=True, slots=True)
class AgyAcpSessionResult:
    """Verified outcome of an ACP session allocation/load/resume request."""

    ok: bool
    action: Literal["new", "load", "resume"]
    session_id: str | None
    requested_cwd: str
    effective_cwd: str | None
    requested_additional_dirs: tuple[str, ...]
    effective_additional_dirs: tuple[str, ...]
    isolated_app_data_dir: str | None
    isolated_gemini_dir: str | None
    sandbox_enabled: bool
    capabilities: AgyAcpCapabilities | None
    reason: str
    detail: str


def build_agy_acp_command(
    *,
    executable: str = "agy",
    app_data_dir: str | None = None,
    gemini_dir: str | None = None,
    additional_dirs: tuple[str, ...] = (),
    sandbox: bool = True,
    process_per_session: bool = True,
) -> list[str]:
    """Build an isolated `agy acp --stdio` command without permission widening."""
    argv = [executable, "acp", "--stdio"]
    if process_per_session:
        argv.append("--process-per-session")
    if sandbox:
        argv.append("--sandbox")
    if app_data_dir:
        argv.extend(["--app-data-dir", app_data_dir])
    if gemini_dir:
        argv.extend(["--gemini-dir", gemini_dir])
    for directory in additional_dirs:
        if directory and directory.strip():
            argv.extend(["--add-dir", directory])
    return argv


def parse_agy_acp_capabilities(init_result: dict[str, Any]) -> AgyAcpCapabilities:
    """Extract and validate versioned capabilities from ACP `initialize`."""
    if not isinstance(init_result, dict):
        raise ValueError("ACP initialize response must be a JSON object.")
    proto = init_result.get("protocolVersion")
    if isinstance(proto, bool) or not isinstance(proto, int) or proto < 1:
        raise ValueError(f"Unsupported ACP protocolVersion: {proto!r}.")
    agent_info = init_result.get("agentInfo")
    agent_version: str | None = None
    if isinstance(agent_info, dict):
        raw_ver = agent_info.get("version")
        if isinstance(raw_ver, str) and raw_ver.strip():
            agent_version = raw_ver.strip()
    agent_caps = init_result.get("agentCapabilities")
    if not isinstance(agent_caps, dict):
        agent_caps = {}
    session_caps = agent_caps.get("sessionCapabilities")
    if not isinstance(session_caps, dict):
        session_caps = {}
    return AgyAcpCapabilities(
        protocol_version=proto,
        agent_version=agent_version,
        load_session=bool(agent_caps.get("loadSession") is True),
        resume_session=bool(session_caps.get("resume") is True),
        additional_directories=bool(session_caps.get("additionalDirectories") is True),
    )


class AgyAcpReadinessAdapter:
    """Offline-qualified ACP adapter using an injected JSON-RPC transport."""

    def __init__(
        self,
        transport: AcpJsonRpcTransport,
        *,
        expected_version_prefix: str | None = None,
    ) -> None:
        self._transport = transport
        self._expected_version_prefix = expected_version_prefix

    def initialize(self) -> AgyAcpCapabilities:
        caps = parse_agy_acp_capabilities(
            self._transport.call("initialize", {"protocolVersion": 1})
        )
        if self._expected_version_prefix and (
            not caps.agent_version or not caps.agent_version.startswith(self._expected_version_prefix)
        ):
            raise ValueError(
                f"AGY ACP version mismatch: expected prefix {self._expected_version_prefix!r}, got {caps.agent_version!r}."
            )
        return caps

    def open_session(
        self,
        *,
        action: Literal["new", "load", "resume"],
        cwd: str,
        session_id: str | None = None,
        additional_dirs: tuple[str, ...] = (),
        app_data_dir: str | None = None,
        gemini_dir: str | None = None,
        sandbox: bool = True,
    ) -> AgyAcpSessionResult:
        caps = self.initialize()
        if action == "load" and not caps.load_session:
            return AgyAcpSessionResult(
                ok=False,
                action=action,
                session_id=session_id,
                requested_cwd=cwd,
                effective_cwd=None,
                requested_additional_dirs=additional_dirs,
                effective_additional_dirs=(),
                isolated_app_data_dir=app_data_dir,
                isolated_gemini_dir=gemini_dir,
                sandbox_enabled=sandbox,
                capabilities=caps,
                reason="acp_load_session_unsupported",
                detail="ACP agentCapabilities.loadSession is false.",
            )
        if action == "resume" and not caps.resume_session:
            return AgyAcpSessionResult(
                ok=False,
                action=action,
                session_id=session_id,
                requested_cwd=cwd,
                effective_cwd=None,
                requested_additional_dirs=additional_dirs,
                effective_additional_dirs=(),
                isolated_app_data_dir=app_data_dir,
                isolated_gemini_dir=gemini_dir,
                sandbox_enabled=sandbox,
                capabilities=caps,
                reason="acp_resume_session_unsupported",
                detail="ACP sessionCapabilities.resume is false.",
            )
        if additional_dirs and not caps.additional_directories:
            return AgyAcpSessionResult(
                ok=False,
                action=action,
                session_id=session_id,
                requested_cwd=cwd,
                effective_cwd=None,
                requested_additional_dirs=additional_dirs,
                effective_additional_dirs=(),
                isolated_app_data_dir=app_data_dir,
                isolated_gemini_dir=gemini_dir,
                sandbox_enabled=sandbox,
                capabilities=caps,
                reason="acp_additional_directories_unsupported",
                detail="ACP sessionCapabilities.additionalDirectories is false.",
            )
        params: dict[str, Any] = {"cwd": cwd, "mcpServers": []}
        if additional_dirs:
            params["additionalDirectories"] = list(additional_dirs)
        if action in {"load", "resume"}:
            if not session_id or not session_id.strip():
                return AgyAcpSessionResult(
                    ok=False,
                    action=action,
                    session_id=None,
                    requested_cwd=cwd,
                    effective_cwd=None,
                    requested_additional_dirs=additional_dirs,
                    effective_additional_dirs=(),
                    isolated_app_data_dir=app_data_dir,
                    isolated_gemini_dir=gemini_dir,
                    sandbox_enabled=sandbox,
                    capabilities=caps,
                    reason="acp_session_id_required",
                    detail=f"ACP session/{action} requires an explicit sessionId.",
                )
            params["sessionId"] = session_id

        result = self._transport.call(f"session/{action}", params)
        returned_id = result.get("sessionId") if isinstance(result, dict) else None
        if action in {"load", "resume"} and returned_id != session_id:
            return AgyAcpSessionResult(
                ok=False,
                action=action,
                session_id=returned_id if isinstance(returned_id, str) else None,
                requested_cwd=cwd,
                effective_cwd=None,
                requested_additional_dirs=additional_dirs,
                effective_additional_dirs=(),
                isolated_app_data_dir=app_data_dir,
                isolated_gemini_dir=gemini_dir,
                sandbox_enabled=sandbox,
                capabilities=caps,
                reason="acp_session_identity_mismatch",
                detail=f"Expected sessionId {session_id!r}, got {returned_id!r}.",
            )
        if not isinstance(returned_id, str) or not returned_id.strip():
            return AgyAcpSessionResult(
                ok=False,
                action=action,
                session_id=None,
                requested_cwd=cwd,
                effective_cwd=None,
                requested_additional_dirs=additional_dirs,
                effective_additional_dirs=(),
                isolated_app_data_dir=app_data_dir,
                isolated_gemini_dir=gemini_dir,
                sandbox_enabled=sandbox,
                capabilities=caps,
                reason="acp_missing_session_id",
                detail="ACP response missing non-empty sessionId.",
            )
        eff_cwd = result.get("cwd") if isinstance(result.get("cwd"), str) else None
        raw_add = result.get("additionalDirectories")
        eff_add = tuple(str(x) for x in raw_add) if isinstance(raw_add, list) else ()
        return AgyAcpSessionResult(
            ok=True,
            action=action,
            session_id=returned_id,
            requested_cwd=cwd,
            effective_cwd=eff_cwd,
            requested_additional_dirs=additional_dirs,
            effective_additional_dirs=eff_add,
            isolated_app_data_dir=app_data_dir,
            isolated_gemini_dir=gemini_dir,
            sandbox_enabled=sandbox,
            capabilities=caps,
            reason="acp_session_ready",
            detail="ACP session verified via injected transport.",
        )


@dataclass(frozen=True, slots=True)
class GoalStatusSnapshot:
    """Read-only native goal status without conflating slot.workflow_type."""

    provider: str
    native_session_id: str | None
    slot_workflow_type: str | None
    native_goal_state: GoalState
    goal_api_supported: bool
    objective_digest: str | None
    reason: str
    detail: str


@dataclass(frozen=True, slots=True)
class GoalActionPlan:
    """Explicit goal activation/replacement/cancellation or plain-objective fallback."""

    supported: bool
    mode: Literal["interactive_slash_goal_only", "plain_objective_fallback"]
    action: Literal["activate", "replace", "cancel", "fallback"]
    target_session_id: str | None
    objective: str | None
    starts_new_turn: bool
    widens_permissions: bool
    reason: str
    detail: str
    metadata: dict[str, Any] = field(default_factory=dict)


class AgyGoalAdapter:
    """Boundary adapter for AGY `/goal` (interactive-only in agy 1.5.25).

    Installed `agy 1.5.25` exposes `/goal` as an interactive slash command and
    IDE/App state, with no non-interactive CLI `--goal` flag or ACP goal RPC.
    Read-only status queries therefore return `unknown` rather than inferring
    goal completion from `slot.workflow_type` or process exit.
    """

    provider = Provider.AGY.value

    def read_goal_status(
        self,
        *,
        native_session_id: str | None,
        slot_workflow_type: str | None,
        observed_goal_state: GoalState | None = None,
        objective_digest: str | None = None,
    ) -> GoalStatusSnapshot:
        """Return observed goal status or explicit `unknown` when unobservable."""
        state: GoalState = observed_goal_state if observed_goal_state in {"active", "completed", "cancelled"} else "unknown"
        return GoalStatusSnapshot(
            provider=self.provider,
            native_session_id=native_session_id,
            slot_workflow_type=slot_workflow_type,
            native_goal_state=state,
            goal_api_supported=False,
            objective_digest=objective_digest,
            reason="agy_no_readonly_goal_api" if state == "unknown" else "explicit_observed_goal_state",
            detail=(
                "agy 1.5.25 CLI/ACP exposes no read-only goal status API; "
                "slot.workflow_type does not imply native goal state."
            ),
        )

    def plan_goal_action(
        self,
        *,
        action: Literal["activate", "replace", "cancel"],
        native_session_id: str | None,
        objective: str | None = None,
        previous_objective_digest: str | None = None,
        new_objective_digest: str | None = None,
        interactive_surface_available: bool = False,
    ) -> GoalActionPlan:
        """Plan explicit interactive `/goal` or plain-objective fallback.

        Never triggers an implicit restart, silent new turn, duplicate
        objective submission, or permission widening.
        """
        if action in {"activate", "replace"} and (not objective or not objective.strip()):
            raise ValueError(f"AGY goal {action} requires a non-empty objective.")
        if (
            action == "replace"
            and previous_objective_digest
            and new_objective_digest
            and previous_objective_digest == new_objective_digest
        ):
            return GoalActionPlan(
                supported=False,
                mode="plain_objective_fallback",
                action="fallback",
                target_session_id=native_session_id,
                objective=None,
                starts_new_turn=False,
                widens_permissions=False,
                reason="duplicate_objective_suppressed",
                detail="Objective digest matches current active objective; no duplicate submission.",
            )
        if not interactive_surface_available or not native_session_id:
            return GoalActionPlan(
                supported=False,
                mode="plain_objective_fallback",
                action="fallback",
                target_session_id=native_session_id,
                objective=objective.strip() if objective else None,
                starts_new_turn=False,
                widens_permissions=False,
                reason="agy_non_interactive_goal_unsupported",
                detail=(
                    "agy 1.5.25 has no non-interactive CLI/ACP goal RPC; "
                    "retain explicit plain-objective fallback without implicit turn or restart."
                ),
            )
        if action == "cancel":
            return GoalActionPlan(
                supported=True,
                mode="interactive_slash_goal_only",
                action="cancel",
                target_session_id=native_session_id,
                objective=None,
                starts_new_turn=False,
                widens_permissions=False,
                reason="interactive_cancellation_instruction_required",
                detail="AGY has no /cancel-goal command; user cancels interactively or via stop control.",
            )
        return GoalActionPlan(
            supported=True,
            mode="interactive_slash_goal_only",
            action=action,
            target_session_id=native_session_id,
            objective=f"/goal {objective.strip()}",
            starts_new_turn=False,
            widens_permissions=False,
            reason="interactive_slash_goal_prepared",
            detail="Prepared interactive `/goal` directive for explicit operator submission; never auto-submitted.",
        )
