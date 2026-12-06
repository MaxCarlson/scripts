"""Passive, content-free skill evidence normalization and cursor persistence."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from .identifiers import now_utc_iso
from .materializer import SQLiteMaterializer
from .models import EventEnvelope, EventType

MAX_SOURCE_BYTES_PER_SYNC = 4 * 1024 * 1024
MAX_RECORD_BYTES = 256 * 1024
_SKILL_NAME_RE = re.compile(r"^[\w][\w .+@/-]{0,127}$", re.UNICODE)
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_ENVIRONMENT_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


class SkillEvidenceKind(StrEnum):
    EXPLICIT_ACTIVATION = "explicit_activation"
    INSTRUCTION_READ = "instruction_read"
    SUPPORTING_RESOURCE_ACCESS = "supporting_resource_access"
    PROCEDURE_EXECUTION = "procedure_execution"


class ProcedureOutcome(StrEnum):
    STARTED = "started"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class AttributionStatus(StrEnum):
    EXACT = "exact"
    UNATTRIBUTED = "unattributed"
    AMBIGUOUS = "ambiguous"


class SourceCoverageStatus(StrEnum):
    SCANNED = "scanned"
    PARTIAL = "partial"
    UNSUPPORTED = "unsupported"
    UNAVAILABLE = "unavailable"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class SkillObservation:
    """A normalized evidence record that never contains transcript or resource text."""

    event_id: str
    provider: str
    environment_id: str
    native_session_id: str
    skill_id: str
    skill_name: str
    identity_status: str
    revision: str | None
    evidence_kind: str
    source_timestamp: str
    source_event_type: str
    attribution_status: str
    activation_id: str | None = None
    slot_id: str | None = None
    gui_id: str | None = None
    gui_alias: str | None = None
    agent_number: int | None = None
    agent_name: str | None = None
    procedure_outcome: str | None = None

    def to_payload(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class SourceCoverage:
    provider: str
    environment_id: str | None
    native_session_id: str | None
    status: str
    records_read: int = 0
    observations_written: int = 0
    cursor_bytes: int = 0
    detail: str = ""


def _canonical_name(value: str) -> str:
    name = " ".join(value.strip().split())
    if not name or not _SKILL_NAME_RE.fullmatch(name):
        raise ValueError("skill name is empty or contains unsupported characters")
    return name.casefold()


def canonical_skill_identity(
    provider: str,
    skill_name: str,
    *,
    resource_id: str | None = None,
    native_skill_id: str | None = None,
    revision: str | None = None,
) -> tuple[str, str | None]:
    """Return stable packaged or provider-local identity and a verified revision token.

    Packaged resource IDs are supplied by the existing local_agent_bridge resolver.
    An arbitrary digest is not accepted as a revision unless it is canonical SHA-256.
    """
    provider_name = provider.strip().casefold()
    if provider_name not in {"codex", "agy", "claude"}:
        raise ValueError("unsupported provider")
    _canonical_name(skill_name)
    if resource_id:
        stable_resource_id = resource_id.strip()
        if not stable_resource_id or len(stable_resource_id) > 256:
            raise ValueError("invalid packaged resource ID")
        identity = f"local-agent-bridge:{stable_resource_id}"
    elif native_skill_id:
        stable_native_id = native_skill_id.strip()
        if not stable_native_id or len(stable_native_id) > 512:
            raise ValueError("invalid provider skill ID")
        identity = f"{provider_name}:native:{hashlib.sha256(stable_native_id.encode('utf-8')).hexdigest()}"
    else:
        raise ValueError("a canonical packaged resource or provider-native skill ID is required")
    normalized_revision = revision.casefold() if revision else None
    if normalized_revision and not _DIGEST_RE.fullmatch(normalized_revision):
        raise ValueError("skill revision must be a SHA-256 digest")
    return identity, normalized_revision


def _packaged_skill_metadata(provider: str, skill_name: str) -> tuple[str, str] | None:
    """Resolve an active packaged custom skill through local_agent_bridge metadata."""
    if provider not in {"codex", "agy"}:
        return None
    try:
        workflow_install = importlib.import_module("local_agent_bridge.setup.workflow_install")
        sources = workflow_install.custom_skill_sources()
        match = next((name for name in sources if name.casefold() == skill_name.strip().casefold()), None)
        if match is None:
            return None
        resource_id = workflow_install.custom_skill_resource_id(provider, match)
        raw = (sources[match] / "SKILL.md").read_bytes()
    except (ImportError, AttributeError, OSError, ValueError):
        return None
    return resource_id, hashlib.sha256(raw).hexdigest()


def _parse_timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("native skill record is missing a source timestamp")
    timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if timestamp.tzinfo is None:
        raise ValueError("native skill record timestamp must include a timezone")
    return timestamp.astimezone(UTC)


def _event_id(source_key: str, offset: int, raw_line: bytes, evidence: dict[str, Any]) -> str:
    canonical = json.dumps(evidence, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(source_key.encode("utf-8") + b"\0" + str(offset).encode() + b"\0" +
                            hashlib.sha256(raw_line).digest() + b"\0" + canonical).hexdigest()
    return f"skill_{digest}"


def _file_anchor(path: Path, offset: int, *, stream: Any | None = None) -> str:
    start = max(0, offset - 4096)
    if stream is None:
        with path.open("rb") as handle:
            handle.seek(start)
            data = handle.read(offset - start)
    else:
        current = stream.tell()
        stream.seek(start)
        data = stream.read(offset - start)
        stream.seek(current)
    return hashlib.sha256(data).hexdigest()


def normalize_native_skill_record(
    provider: str,
    environment_id: str,
    native_session_id: str,
    record: dict[str, Any],
    *,
    source_key: str,
    byte_offset: int,
    raw_line: bytes,
) -> SkillObservation | None:
    """Normalize only an explicit provider record; unknown record schemas are ignored.

    Adapters may pass the provider's explicit `skill_evidence` object here after
    validating the native record envelope. A name mention or uncompleted tool call
    is intentionally insufficient evidence.
    """
    provider_name = provider.strip().casefold()
    if provider_name not in {"codex", "agy", "claude"}:
        raise ValueError("unsupported provider")
    evidence = record.get("skill_evidence")
    if not isinstance(evidence, dict) or evidence.get("schema_version") != 1:
        return None
    kind = evidence.get("kind")
    if kind not in {entry.value for entry in SkillEvidenceKind}:
        return None
    procedure_outcome = None
    if kind == SkillEvidenceKind.PROCEDURE_EXECUTION.value:
        raw_outcome = evidence.get("outcome")
        if raw_outcome is None and evidence.get("succeeded") is True:
            raw_outcome = ProcedureOutcome.SUCCEEDED.value
        if raw_outcome not in {entry.value for entry in ProcedureOutcome}:
            return None
        procedure_outcome = str(raw_outcome)
    elif evidence.get("succeeded") is not True:
        return None
    skill = evidence.get("skill")
    if not isinstance(skill, dict) or not isinstance(skill.get("name"), str):
        return None
    _canonical_name(skill["name"])
    if kind == SkillEvidenceKind.PROCEDURE_EXECUTION.value and not (
        skill.get("resource_id") or skill.get("skill_id")
    ):
        return None
    revision = evidence.get("revision") or skill.get("revision")
    packaged = _packaged_skill_metadata(provider_name, skill["name"])
    recorded_resource_id = skill.get("resource_id") if isinstance(skill.get("resource_id"), str) else None
    # Current files may verify a stable resource ID, but their digest is not
    # historical evidence. Name-only matching must never rewrite provenance.
    resource_id = recorded_resource_id if packaged and recorded_resource_id == packaged[0] else None
    native_skill_id = skill.get("skill_id") if isinstance(skill.get("skill_id"), str) else None
    if resource_id or native_skill_id:
        skill_id, verified_revision = canonical_skill_identity(
            provider_name,
            skill["name"],
            resource_id=resource_id if isinstance(resource_id, str) else None,
            native_skill_id=native_skill_id,
            revision=revision if isinstance(revision, str) else None,
        )
        identity_status = "resolved"
    else:
        # Keep unresolved same-name resources separate instead of guessing that they share identity.
        event_specific = hashlib.sha256(
            f"{provider_name}\0{native_session_id}\0{source_key}\0{byte_offset}\0{skill['name']}".encode("utf-8")
        ).hexdigest()
        skill_id = f"{provider_name}:unresolved:{event_specific}"
        verified_revision = revision.casefold() if isinstance(revision, str) and _DIGEST_RE.fullmatch(revision.casefold()) else None
        identity_status = "unresolved"
    source_time = _parse_timestamp(record.get("timestamp") or evidence.get("timestamp"))
    compact_identity = {
        "kind": kind,
        "skill_id": skill_id,
        "revision": verified_revision,
        "source_type": str(record.get("type") or "native_skill_record")[:80],
    }
    if not _ENVIRONMENT_ID_RE.fullmatch(environment_id) or not native_session_id.strip() or len(native_session_id) > 512:
        raise ValueError("environment and native session identities are required")
    return SkillObservation(
        event_id=_event_id(source_key, byte_offset, raw_line, compact_identity),
        provider=provider_name,
        environment_id=environment_id,
        native_session_id=native_session_id,
        skill_id=skill_id,
        skill_name=" ".join(skill["name"].strip().split()),
        identity_status=identity_status,
        revision=verified_revision,
        evidence_kind=kind,
        source_timestamp=source_time.isoformat().replace("+00:00", "Z"),
        source_event_type="provider_skill_record",
        attribution_status=AttributionStatus.UNATTRIBUTED.value,
        procedure_outcome=procedure_outcome,
    )


def attribute_historical_activation(
    observation: SkillObservation,
    activations: list[dict[str, Any]],
) -> SkillObservation:
    """Attach an observation only when its exact session maps to one activation."""
    observed = _parse_timestamp(observation.source_timestamp)
    ordered_activations: list[tuple[dict[str, Any], datetime]] = []
    for activation in activations:
        try:
            activation_time = _parse_timestamp(activation.get("activated_at"))
        except (ValueError, TypeError):
            continue
        ordered_activations.append((activation, activation_time))
    candidates: list[dict[str, Any]] = []
    for activation, activated in ordered_activations:
        if (activation.get("provider"), activation.get("environment_id"), activation.get("native_session_id")) != (
            observation.provider, observation.environment_id, observation.native_session_id
        ):
            continue
        next_in_slot = [
            at for later, at in ordered_activations
            if later.get("slot_id") == activation.get("slot_id")
            and int(later.get("sequence", 0)) > int(activation.get("sequence", 0))
        ]
        if activated <= observed and (not next_in_slot or observed < min(next_in_slot)):
            candidates.append(activation)
    if not candidates:
        return observation
    if len(candidates) != 1:
        from dataclasses import replace

        return replace(observation, attribution_status=AttributionStatus.AMBIGUOUS.value)
    activation = candidates[0]
    from dataclasses import replace

    return replace(
        observation,
        attribution_status=AttributionStatus.EXACT.value,
        activation_id=str(activation.get("activation_id") or "") or None,
        slot_id=str(activation.get("slot_id") or "") or None,
        gui_id=str(activation.get("gui_id") or "") or None,
        gui_alias=str(activation.get("gui_alias") or "") or None,
        agent_number=activation.get("agent_number"),
        agent_name=str(activation.get("agent_name") or "") or None,
    )


class SkillObservationStore:
    """Publish normalized observations and monotonic source cursors via existing stores."""

    def __init__(self, materializer: SQLiteMaterializer) -> None:
        self.materializer = materializer

    @staticmethod
    def scanner_id(source_key: str) -> str:
        return "llmd64:" + hashlib.sha256(source_key.encode("utf-8")).hexdigest()

    def get_cursor(self, source_key: str) -> dict[str, Any] | None:
        scanner_id = self.scanner_id(source_key)
        conn = self.materializer._connect_ro()
        if conn is None:
            return None
        with closing(conn):
            row = conn.execute("SELECT cursor_json FROM scan_state WHERE scanner_id = ?", (scanner_id,)).fetchone()
            return json.loads(row[0]) if row else None

    def publish(self, observations: list[SkillObservation]) -> int:
        if not observations:
            return 0
        with self.materializer._writer_lock():
            conn = self.materializer._connect_ro()
            existing: set[str] = set()
            if conn is not None:
                with closing(conn):
                    ids = [observation.event_id for observation in observations]
                    placeholders = ",".join("?" for _ in ids)
                    existing = {str(row[0]) for row in conn.execute(
                        f"SELECT event_id FROM activity_events WHERE event_id IN ({placeholders})", ids
                    ).fetchall()}
            events: list[EventEnvelope] = []
            for observation in observations:
                if observation.event_id in existing:
                    continue
                prior = self._read_spooled_event(observation)
                if prior is not None:
                    events.append(prior)
                    continue
                events.append(EventEnvelope(
                    event_id=observation.event_id,
                    event_schema_version=1,
                    event_type=EventType.SKILL_USAGE_OBSERVED.value,
                    provider=observation.provider,
                    environment_id=observation.environment_id,
                    native_session_id=observation.native_session_id,
                    source_timestamp=observation.source_timestamp,
                    observed_timestamp=now_utc_iso(),
                    source_adapter_version="llmd64-v1",
                    payload=observation.to_payload(),
                ))
            self.materializer.publish_events(events)
        return len(events)

    def _read_spooled_event(self, observation: SkillObservation) -> EventEnvelope | None:
        event_dir = self.materializer.home_dir / "events" / observation.environment_id
        matches = list(event_dir.glob(f"*_{observation.event_id}.json")) if event_dir.is_dir() else []
        if not matches:
            return None
        if len(matches) != 1 or matches[0].stat().st_size > 1_048_576:
            raise ValueError("existing skill event spool evidence is ambiguous or oversized")
        data = json.loads(matches[0].read_text(encoding="utf-8"))
        prior = EventEnvelope.from_dict(data)
        if (
            prior.event_id != observation.event_id
            or prior.event_type != EventType.SKILL_USAGE_OBSERVED.value
            or prior.provider != observation.provider
            or prior.environment_id != observation.environment_id
            or prior.native_session_id != observation.native_session_id
            or prior.source_timestamp != observation.source_timestamp
            or prior.payload != observation.to_payload()
        ):
            raise ValueError("existing skill event ID conflicts with normalized evidence")
        return prior

    def advance_cursor(self, source_key: str, cursor: dict[str, Any]) -> None:
        scanner_id = self.scanner_id(source_key)
        encoded = json.dumps(cursor, sort_keys=True, separators=(",", ":"))
        with self.materializer._writer_lock(), closing(self.materializer._connect_rw()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT cursor_json FROM scan_state WHERE scanner_id = ?", (scanner_id,)).fetchone()
            current = json.loads(row[0]) if row else {}
            if int(cursor.get("byte_offset", 0)) >= int(current.get("byte_offset", 0)):
                conn.execute(
                    "INSERT INTO scan_state(scanner_id, cursor_json, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(scanner_id) DO UPDATE SET cursor_json=excluded.cursor_json, updated_at=excluded.updated_at",
                    (scanner_id, encoded, now_utc_iso()),
                )
            conn.commit()


class SkillObservabilityService:
    """Query and report coverage for normalized observations in LLMD's event projection."""

    def __init__(self, dispatcher: Any) -> None:
        self.dispatcher = dispatcher

    def activations_for_session(
        self, provider: str, environment_id: str, native_session_id: str
    ) -> list[dict[str, Any]]:
        """Return immutable matching activation facts, without substituting current slot metadata."""
        activations = self.dispatcher._rows(
            "SELECT activation_id, slot_id, sequence, provider, environment_id, native_session_id, activated_at "
            "FROM agent_slot_activations WHERE provider = ? AND environment_id = ? AND native_session_id = ? "
            "ORDER BY sequence",
            (provider, environment_id, native_session_id),
        )
        return [
            {**activation, **self._historical_slot_identity(
                str(activation["slot_id"]), str(activation["activated_at"])
            )}
            for activation in activations
        ]

    def _historical_slot_identity(self, slot_id: str, activated_at: str) -> dict[str, Any]:
        """Reconstruct GUI membership and label/number as observed at an activation time."""
        events = self.dispatcher._rows(
            "SELECT event_type, source_timestamp, payload_json FROM activity_events "
            "WHERE event_type IN (?, ?, ?, ?, ?) AND source_timestamp <= ? "
            "ORDER BY source_timestamp, event_id",
            (
                "dispatcher.slot_created", "dispatcher.agent_number_assigned", "dispatcher.slot_transferred",
                "dispatcher.gui_registered", "dispatcher.gui_renamed", activated_at,
            ),
        )
        gui_aliases: dict[str, str] = {}
        slot_state: dict[str, Any] = {}
        for event in events:
            try:
                payload = json.loads(event["payload_json"])
            except (TypeError, json.JSONDecodeError):
                continue
            event_type = event["event_type"]
            if event_type in {"dispatcher.gui_registered", "dispatcher.gui_renamed"}:
                gui_id = str(payload.get("gui_id") or "")
                alias = payload.get("alias")
                if gui_id and isinstance(alias, str):
                    gui_aliases[gui_id] = alias
            elif str(payload.get("slot_id") or "") == slot_id:
                if event_type == "dispatcher.slot_created":
                    slot_state = {
                        "slot_id": slot_id,
                        "gui_id": payload.get("gui_id"),
                        "agent_name": payload.get("name"),
                        "agent_number": payload.get("agent_number"),
                    }
                elif event_type == "dispatcher.agent_number_assigned":
                    slot_state["agent_number"] = payload.get("agent_number")
                elif event_type == "dispatcher.slot_transferred":
                    slot_state["gui_id"] = payload.get("destination_gui_id")
                    slot_state["agent_number"] = payload.get("destination_agent_number")
        gui_id = str(slot_state.get("gui_id") or "")
        return {
            **slot_state,
            "gui_alias": gui_aliases.get(gui_id),
        }

    def query(
        self,
        *,
        gui: str | None = None,
        agent: str | None = None,
        provider: str | None = None,
        skill: str | None = None,
        since: str | None = None,
        until: str | None = None,
    ) -> list[dict[str, Any]]:
        since_time = _parse_timestamp(since) if since else None
        until_time = _parse_timestamp(until) if until else None
        if since_time and until_time and since_time > until_time:
            raise ValueError("--since must not be later than --until")
        rows = self.dispatcher._rows(
            "SELECT event_id, provider, environment_id, native_session_id, source_timestamp, "
            "observed_timestamp, payload_json FROM activity_events "
            "WHERE event_type = 'skill.usage_observed' ORDER BY source_timestamp, event_id"
        )
        output: list[dict[str, Any]] = []
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, json.JSONDecodeError):
                continue
            timestamp = str(row["source_timestamp"])
            try:
                event_time = _parse_timestamp(timestamp)
            except ValueError:
                continue
            if since_time and event_time < since_time:
                continue
            if until_time and event_time > until_time:
                continue
            if provider and row.get("provider", "").casefold() != provider.casefold():
                continue
            if skill and skill.casefold() not in str(payload.get("skill_name") or "").casefold() and skill.casefold() not in str(
                payload.get("skill_id") or ""
            ).casefold():
                continue
            if gui and gui.casefold() not in str(payload.get("gui_alias") or "").casefold() and gui.casefold() != str(
                payload.get("gui_id") or ""
            ).casefold():
                continue
            if agent:
                agent_number = payload.get("agent_number")
                agent_name = str(payload.get("agent_name") or "")
                if agent.casefold() != agent_name.casefold() and agent != str(agent_number):
                    continue
            output.append({
                "event_id": row["event_id"],
                "provider": row["provider"],
                "environment_id": row["environment_id"],
                "native_session_id": row["native_session_id"],
                "source_timestamp": timestamp,
                "observed_timestamp": row["observed_timestamp"],
                **payload,
            })
        return output

    def coverage(self) -> dict[str, Any]:
        conn = self.dispatcher.materializer._connect_ro()
        cursors: list[dict[str, Any]] = []
        if conn is not None:
            with closing(conn):
                rows = conn.execute(
                    "SELECT scanner_id, cursor_json, updated_at FROM scan_state "
                    "WHERE scanner_id LIKE 'llmd64:%' ORDER BY updated_at DESC"
                ).fetchall()
                for row in rows:
                    try:
                        cursor = json.loads(row["cursor_json"])
                    except (TypeError, json.JSONDecodeError):
                        cursor = {}
                    cursors.append({
                        "source_id": row["scanner_id"],
                        "byte_offset": cursor.get("byte_offset", 0),
                        "file_size_observed": cursor.get("file_size_observed"),
                        "updated_at": row["updated_at"],
                    })
        return {
            "providers": {
                "claude": {"status": "unsupported", "detail": "transcript record schema is internal and not yet qualified"},
                "codex": {"status": "unsupported", "detail": "rollout skill-evidence schema is not yet qualified"},
                "agy": {"status": "unsupported", "detail": "available summary index does not expose skill-use evidence"},
            },
            "sources": cursors,
        }


def scan_jsonl_source(
    path: Path,
    *,
    provider: str,
    environment_id: str,
    native_session_id: str,
    source_key: str,
    store: SkillObservationStore,
    activations: list[dict[str, Any]],
    max_bytes: int = MAX_SOURCE_BYTES_PER_SYNC,
) -> SourceCoverage:
    """Read bounded complete JSONL records; publish before advancing the byte cursor."""
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    try:
        stat = path.stat()
        if not path.is_file():
            return SourceCoverage(provider, environment_id, native_session_id,
                                  SourceCoverageStatus.UNAVAILABLE.value, detail="source is not a regular file")
        identity = {"device": int(getattr(stat, "st_dev", 0)), "inode": int(getattr(stat, "st_ino", 0))}
        incarnation_key = f"{source_key}:{identity['device']}:{identity['inode']}"
        cursor = store.get_cursor(incarnation_key) or {}
        offset = min(int(cursor.get("byte_offset", 0)), int(stat.st_size))
        anchor = _file_anchor(path, offset)
        if cursor and cursor.get("anchor_sha256") != anchor:
            incarnation_key = f"{incarnation_key}:{anchor}"
            cursor = store.get_cursor(incarnation_key) or {}
            offset = min(int(cursor.get("byte_offset", 0)), int(stat.st_size))
            if cursor and cursor.get("anchor_sha256") != _file_anchor(path, offset):
                offset = 0
            anchor = _file_anchor(path, offset)
        captured_end = min(int(stat.st_size), offset + max_bytes)
        observations: list[SkillObservation] = []
        records_read = 0
        schema_records = 0
        next_offset = offset
        partial_reason = ""
        with path.open("rb") as stream:
            opened = stream.fileno()
            opened_before = os.fstat(opened)
            if _file_anchor(path, offset, stream=stream) != anchor:
                return SourceCoverage(provider, environment_id, native_session_id,
                                      SourceCoverageStatus.PARTIAL.value, detail="source changed before scanning; cursor was not advanced")
            stream.seek(offset)
            while stream.tell() < captured_end:
                line_offset = stream.tell()
                line = stream.readline(min(MAX_RECORD_BYTES + 1, captured_end - line_offset))
                if not line:
                    break
                if len(line) > MAX_RECORD_BYTES:
                    partial_reason = "record exceeds size limit; cursor stopped before the record"
                    break
                if not line.endswith(b"\n"):
                    partial_reason = "incomplete trailing record; cursor stopped before the record"
                    break
                records_read += 1
                try:
                    record = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    partial_reason = "malformed JSONL record; cursor stopped before the record"
                    break
                if not isinstance(record, dict):
                    partial_reason = "JSONL record is not an object; cursor stopped before the record"
                    break
                if isinstance(record.get("skill_evidence"), dict) and record["skill_evidence"].get("schema_version") == 1:
                    schema_records += 1
                try:
                    observation = normalize_native_skill_record(
                        provider, environment_id, native_session_id, record,
                        source_key=source_key, byte_offset=line_offset, raw_line=line,
                    )
                except (TypeError, ValueError):
                    observation = None
                if observation:
                    observations.append(attribute_historical_activation(observation, activations))
                next_offset = stream.tell()
            anchor_after = _file_anchor(path, next_offset, stream=stream)
            opened_stat = os.fstat(opened)
        after_stat = path.stat()
        opened_identity = {"device": int(getattr(opened_stat, "st_dev", 0)),
                           "inode": int(getattr(opened_stat, "st_ino", 0))}
        after_identity = {"device": int(getattr(after_stat, "st_dev", 0)),
                          "inode": int(getattr(after_stat, "st_ino", 0))}
        if (
            identity != opened_identity
            or identity != after_identity
            or after_stat.st_size < next_offset
            or (opened_before.st_size, opened_before.st_mtime_ns)
            != (opened_stat.st_size, opened_stat.st_mtime_ns)
        ):
            return SourceCoverage(provider, environment_id, native_session_id,
                                  SourceCoverageStatus.PARTIAL.value, records_read, len(observations), offset,
                                  "source changed while it was being scanned; cursor was not advanced")
        if records_read and not schema_records and not partial_reason:
            return SourceCoverage(provider, environment_id, native_session_id,
                                  SourceCoverageStatus.UNSUPPORTED.value, records_read, 0, offset,
                                  "no qualified skill-evidence record schema was recognized; cursor was not advanced")
        newly_written = store.publish(observations)
        cursor_value = {
            "schema_version": 1,
            "file_identity": identity,
            "byte_offset": next_offset,
            "anchor_sha256": anchor_after,
            "file_size_observed": int(stat.st_size),
            "updated_at": now_utc_iso(),
        }
        store.advance_cursor(incarnation_key, cursor_value)
        status = SourceCoverageStatus.PARTIAL.value if partial_reason or captured_end < stat.st_size else SourceCoverageStatus.SCANNED.value
        return SourceCoverage(provider, environment_id, native_session_id, status, records_read,
                              newly_written, next_offset, partial_reason or (
                                  "per-sync byte limit reached" if captured_end < stat.st_size else ""))
    except OSError as exc:
        return SourceCoverage(provider, environment_id, native_session_id, SourceCoverageStatus.FAILED.value,
                              detail=f"source read failed ({type(exc).__name__})")
