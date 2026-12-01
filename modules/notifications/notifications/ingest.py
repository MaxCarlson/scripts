"""Authenticated local loopback HTTP ingestion server using FastAPI."""

from __future__ import annotations

import hmac
import asyncio
import json
import logging
import os
from typing import Any, Optional

from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from notifications.agent_lifecycle import AgentLifecycleEvent, lifecycle_event_envelope, render_agent_lifecycle
from notifications.exceptions import (
    IncidentNotFoundError,
    InvalidTransitionError,
    PayloadConflictError,
    StorageError,
    ValidationError,
)
from notifications.lifecycle import IncidentLifecycleEngine
from notifications.models import EventEnvelopeV1
from notifications.storage import StorageEngine

logger = logging.getLogger(__name__)
MAX_PUBLISH_BODY_BYTES = 64 * 1024
MAX_AGENT_LIFECYCLE_BODY_BYTES = 16 * 1024


async def _read_bounded_json(request: Request, max_bytes: int) -> Any:
    """Read one JSON request with a strict byte cap, including chunked bodies."""
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > max_bytes:
                raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="Request body too large")
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid Content-Length") from exc

    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > max_bytes:
            raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="Request body too large")
    try:
        return json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON") from exc


def _environment_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


class AckRequest(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=256)
    actor: Optional[str] = Field(default="api_client", max_length=64)


def create_ingest_app(
    storage: StorageEngine,
    lifecycle: Optional[IncidentLifecycleEngine] = None,
    auth_token: Optional[str] = None,
    default_providers: Optional[list[str]] = None,
    engine: Optional[IncidentLifecycleEngine] = None,
    agent_lifecycle_delivery: Any = None,
    agent_lifecycle_validator: Any = None,
) -> FastAPI:
    """Create an authenticated FastAPI ASGI application for local notification ingestion."""
    if not auth_token:
        raise ValueError("auth_token must be provided for ingestion security")

    engine = engine or lifecycle or IncidentLifecycleEngine(storage)
    providers = default_providers or ["fake_provider"]
    lifecycle_delivery = agent_lifecycle_delivery
    lifecycle_lock = asyncio.Lock()

    app = FastAPI(title="Notifications Ingestion", docs_url=None, redoc_url=None, openapi_url=None)

    def verify_auth(request: Request) -> None:
        auth_header = request.headers.get("authorization", "")
        if not auth_header.startswith("Bearer "):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing or malformed Authorization bearer token",
            )
        token = auth_header[7:].strip()
        if not hmac.compare_digest(token.encode("utf-8"), auth_token.encode("utf-8")):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid Authorization token",
            )

    @app.get("/api/v1/health")
    async def health() -> dict[str, Any]:
        """Minimal public liveness probe."""
        try:
            ver = storage.get_schema_version()
            return {
                "status": "healthy",
                "service": "notifications",
                "schema_version": ver,
            }
        except Exception as exc:
            logger.error("Health check failed: %s", exc)
            return {"status": "degraded", "error": str(exc)}

    @app.post("/api/v1/publish", status_code=status.HTTP_202_ACCEPTED)
    async def publish_event(
        request: Request,
        _auth: None = Depends(verify_auth),
    ) -> dict[str, Any]:
        """Ingest and persist a validated notification event."""
        body = await _read_bounded_json(request, MAX_PUBLISH_BODY_BYTES)

        try:
            event = EventEnvelopeV1.from_dict(body)
        except ValidationError as exc:
            return Response(
                content=f'{{"ok": false, "error": "{str(exc)}"}}',
                status_code=status.HTTP_400_BAD_REQUEST,
                media_type="application/json",
            )

        try:
            result = engine.process_event(event, providers=providers)
            return {"ok": True, "result": result.to_dict()}
        except PayloadConflictError as exc:
            return Response(
                content=f'{{"ok": false, "error": "{str(exc)}"}}',
                status_code=status.HTTP_409_CONFLICT,
                media_type="application/json",
            )
        except StorageError as exc:
            logger.error("Storage error during ingestion: %s", exc)
            return Response(
                content=f'{{"ok": false, "error": "{str(exc)}"}}',
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                media_type="application/json",
            )

    @app.post("/api/v1/agent-lifecycle", status_code=status.HTTP_202_ACCEPTED)
    async def publish_agent_lifecycle(
        request: Request,
        _auth: None = Depends(verify_auth),
    ) -> Any:
        """Deliver a bounded, exact-slot LLMD status to the Windows notification helper."""
        nonlocal lifecycle_delivery
        try:
            body = await _read_bounded_json(request, MAX_AGENT_LIFECYCLE_BODY_BYTES)
            event = AgentLifecycleEvent.model_validate(body)
        except HTTPException:
            raise
        except Exception:
            return Response(
                content='{"ok":false,"error":"invalid_agent_lifecycle"}',
                status_code=status.HTTP_400_BAD_REQUEST,
                media_type="application/json",
            )

        if lifecycle_delivery is None:
            if not all(
                (
                    event.environment_id,
                    event.native_session_id,
                    event.activation_id,
                    event.activation_sequence,
                )
            ):
                return Response(
                    content='{"ok":false,"error":"missing_session_provenance"}',
                    status_code=status.HTTP_400_BAD_REQUEST,
                    media_type="application/json",
                )
            try:
                validator = agent_lifecycle_validator or _current_activation_matches
                if not validator(event):
                    return Response(
                        content='{"ok":false,"error":"stale_session_activation"}',
                        status_code=status.HTTP_409_CONFLICT,
                        media_type="application/json",
                    )
                outbox_event = lifecycle_event_envelope(event)
                async with lifecycle_lock:
                    with storage.connect() as conn:
                        previous = conn.execute(
                            "SELECT occurred_at, labels_json FROM events "
                            "WHERE source = 'llmd' AND incident_key = ? "
                            "ORDER BY received_at DESC, event_id DESC LIMIT 1",
                            (outbox_event.incident_key,),
                        ).fetchone()
                    if previous:
                        import json

                        previous_labels = json.loads(previous["labels_json"])
                        previous_sequence = int(previous_labels.get("activation_sequence", "0"))
                        if event.activation_sequence < previous_sequence or (
                            event.activation_sequence == previous_sequence
                            and event.occurred_at <= previous["occurred_at"]
                        ):
                            return {"ok": True, "status": "superseded", "queued": False}
                    result = engine.process_event(outbox_event, providers=["windows"])
                return {
                    "ok": True,
                    "event_id": result.event_id,
                    "status": event.status,
                    "queued": result.outbox_queued,
                }
            except Exception as exc:
                logger.info("LLMD lifecycle event persistence failed: %s", type(exc).__name__)
                return Response(
                    content='{"ok":false,"error":"lifecycle_persistence_unavailable"}',
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    media_type="application/json",
                )
        try:
            notification = render_agent_lifecycle(
                event,
                suppress_popup=_environment_bool("LLMD_NOTIFICATION_SUPPRESS_BANNER", False),
                sound_enabled=_environment_bool("LLMD_NOTIFICATION_SOUND", True),
            )
            receipt = await lifecycle_delivery.send(notification)
        except Exception as exc:
            logger.info("LLMD lifecycle notification delivery failed: %s", type(exc).__name__)
            return Response(
                content='{"ok":false,"error":"delivery_unavailable"}',
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                media_type="application/json",
            )
        if receipt.status != "provider_accepted":
            return Response(
                content='{"ok":false,"error":"delivery_unavailable"}',
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                media_type="application/json",
            )
        return {"ok": True, "notification_id": notification.notification_id, "status": event.status}

    @app.get("/api/v1/incidents")
    async def list_incidents(
        status_filter: Optional[str] = None,
        limit: int = 50,
        _auth: None = Depends(verify_auth),
    ) -> dict[str, Any]:
        """List current incidents."""
        incidents = storage.list_incidents(status=status_filter, limit=limit)
        return {"ok": True, "incidents": [inc.to_dict() for inc in incidents]}

    @app.post("/api/v1/incidents/{incident_id}/acknowledge")
    async def acknowledge_incident(
        incident_id: str,
        body: AckRequest,
        _auth: None = Depends(verify_auth),
    ) -> dict[str, Any]:
        """Acknowledge an active incident without resolving it."""
        actor_name = f"api:{body.actor}" if body.actor else "api_client"
        try:
            updated = engine.acknowledge_incident(
                incident_id=incident_id,
                actor=actor_name,
                reason=body.reason,
            )
            return {
                "ok": True,
                "status": "acknowledged",
                "incident_id": incident_id,
                "incident": updated.to_dict(),
            }
        except IncidentNotFoundError:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Incident not found")
        except InvalidTransitionError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))

    return app


def _current_activation_matches(event: AgentLifecycleEvent) -> bool:
    """Ask LLMD's read-only projection whether this exact native session is still current."""
    try:
        from agent_continuity.lifecycle_notifications import resolve_slot_for_native_session

        current = resolve_slot_for_native_session(
            event.provider,
            event.environment_id or "",
            event.native_session_id or "",
        )
    except Exception:
        return False
    return bool(
        current
        and current.get("slot_id") == event.slot_id
        and current.get("activation_id") == event.activation_id
        and current.get("activation_sequence") == event.activation_sequence
    )
