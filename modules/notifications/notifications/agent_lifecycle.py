"""Privacy-safe LLMD lifecycle notification rendering."""

from __future__ import annotations

import hashlib
import os
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from notifications.models import RenderedNotification
from notifications.models import EventEnvelopeV1


class AgentLifecycleEvent(BaseModel):
    """Bounded LLMD slot metadata; provider payloads and transcript text are never accepted."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    slot_id: str = Field(min_length=1, max_length=128)
    gui_alias: str = Field(min_length=1, max_length=96)
    agent_number: int = Field(ge=1, le=100_000)
    agent_name: str = Field(min_length=1, max_length=96)
    provider: Literal["codex", "agy", "claude"]
    status: Literal[
        "awaiting_input",
        "approval_required",
        "execution_failure",
        "response_finished",
        "session_exit",
        "resumed",
    ]
    occurred_at: str = Field(min_length=20, max_length=40)
    environment_id: str | None = Field(default=None, max_length=128)
    native_session_id: str | None = Field(default=None, max_length=128)
    activation_id: str | None = Field(default=None, max_length=128)
    activation_sequence: int | None = Field(default=None, ge=1)

    @field_validator("slot_id", "gui_alias", "agent_name")
    @classmethod
    def reject_controls(cls, value: str) -> str:
        if any(ord(char) < 32 for char in value):
            raise ValueError("LLMD identity values cannot contain control characters")
        value = value.strip()
        if not value:
            raise ValueError("LLMD identity values cannot be blank")
        return value

    @field_validator("occurred_at")
    @classmethod
    def require_utc_timestamp(cls, value: str) -> str:
        from datetime import datetime

        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("occurred_at must include a timezone")
        return value


_STATUS_TEXT = {
    "awaiting_input": ("Awaiting input", "info"),
    "approval_required": ("Approval required", "warning"),
    "execution_failure": ("Execution failed", "critical"),
    "response_finished": ("Response finished · input state unknown", "info"),
    "session_exit": ("Session ended", "warning"),
    "resumed": ("Work resumed", "info"),
}
_PROVIDER_TEXT = {"codex": "Codex", "agy": "AGY", "claude": "Claude Code"}
LLMD_APP_USER_MODEL_ID = "MaxCarlson.LLMD.AgentNotifications"


def lifecycle_render_options() -> dict[str, bool]:
    """Read the shared lifecycle toast preferences for immediate and queued delivery."""

    def environment_bool(name: str, default: bool) -> bool:
        raw = os.environ.get(name)
        if raw is None:
            return default
        return raw.strip().lower() in {"1", "true", "yes", "on"}

    return {
        "suppress_popup": environment_bool("LLMD_NOTIFICATION_SUPPRESS_BANNER", False),
        "sound_enabled": environment_bool("LLMD_NOTIFICATION_SOUND", True),
    }


def lifecycle_event_envelope(event: AgentLifecycleEvent) -> EventEnvelopeV1:
    """Map LLMD state into the notifications journal/outbox without exporting provenance."""
    identity = hashlib.sha256(event.slot_id.encode("utf-8")).hexdigest()
    stable_event_key = "\0".join(
        (
            event.slot_id,
            event.activation_id or "unknown-activation",
            str(event.activation_sequence or 0),
            event.provider,
            event.native_session_id or "unknown-session",
            event.status,
            event.occurred_at,
        )
    )
    severity = (
        "critical"
        if event.status == "execution_failure"
        else (
            "warning"
            if event.status in {"approval_required", "session_exit"}
            else "info"
        )
    )
    labels = {
        "slot_id": event.slot_id,
        "gui_alias": event.gui_alias,
        "agent_number": str(event.agent_number),
        "agent_name": event.agent_name,
        "provider": event.provider,
        "status": event.status,
        "environment_id": event.environment_id or "",
        "native_session_id": event.native_session_id or "",
        "activation_id": event.activation_id or "",
        "activation_sequence": str(event.activation_sequence or 0),
    }
    return EventEnvelopeV1(
        schema_version=1,
        event_id=str(uuid.uuid5(uuid.NAMESPACE_URL, stable_event_key)),
        source="llmd",
        kind="agent.lifecycle",
        incident_key=identity,
        severity=severity,
        occurred_at=event.occurred_at,
        summary="LLMD agent lifecycle update",
        labels=labels,
        lifecycle="resolve" if event.status == "resumed" else "open",
    )


def render_agent_lifecycle(
    event: AgentLifecycleEvent,
    *,
    suppress_popup: bool = False,
    sound_enabled: bool = True,
) -> RenderedNotification:
    """Create a bounded notification with deterministic tag/group for one agent slot."""
    status_text, severity = _STATUS_TEXT[event.status]
    identity = hashlib.sha256(event.slot_id.encode("utf-8")).hexdigest()[:32]
    return RenderedNotification(
        notification_id=identity,
        event_id=identity,
        incident_id=identity,
        severity=severity,
        title=f"LLMD — {event.gui_alias}"[:128],
        body=(
            f"Agent #{event.agent_number} — {event.agent_name}\n"
            f"{_PROVIDER_TEXT[event.provider]} · {status_text}\n"
            f"{event.occurred_at}"
        )[:512],
        created_at=event.occurred_at,
        group="llmd",
        tag=identity,
        lifecycle="clear" if event.status == "resumed" else "open",
        suppress_popup=suppress_popup,
        sound_enabled=sound_enabled,
        app_id=LLMD_APP_USER_MODEL_ID,
    )
