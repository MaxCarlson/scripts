"""Privacy-safe LLMD lifecycle notification rendering."""

from __future__ import annotations

import hashlib
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from notifications.models import RenderedNotification


class AgentLifecycleEvent(BaseModel):
    """Bounded LLMD slot metadata; provider payloads and transcript text are never accepted."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    slot_id: str = Field(min_length=1, max_length=128)
    gui_alias: str = Field(min_length=1, max_length=96)
    agent_number: int = Field(ge=1, le=100_000)
    agent_name: str = Field(min_length=1, max_length=96)
    provider: Literal["codex", "agy", "claude"]
    status: Literal[
        "awaiting_input", "approval_required", "execution_failure", "response_finished", "session_exit", "resumed"
    ]
    occurred_at: str = Field(min_length=20, max_length=40)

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
    )
