from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_continuity.materializer import SQLiteMaterializer
from agent_continuity.skill_observability import (
    AttributionStatus,
    SkillEvidenceKind,
    SkillObservabilityService,
    SkillObservationStore,
    SourceCoverageStatus,
    attribute_historical_activation,
    canonical_skill_identity,
    normalize_native_skill_record,
    scan_jsonl_source,
)


def _record(kind: str = "explicit_activation", *, succeeded: bool = True) -> dict:
    return {
        "type": "provider_skill_event",
        "timestamp": "2026-12-01T12:00:00Z",
        "skill_evidence": {
            "schema_version": 1,
            "kind": kind,
            "succeeded": succeeded,
            "skill": {"name": "Review Helpers", "skill_id": "skill-42"},
        },
    }


def _activation(**overrides) -> dict:
    return {
        "activation_id": "activation-1",
        "slot_id": "slot-1",
        "sequence": 1,
        "provider": "claude",
        "environment_id": "env-1",
        "native_session_id": "session-1",
        "activated_at": "2026-12-01T11:00:00Z",
        **overrides,
    }


def test_skill_identity_is_provider_local_unless_bridge_resource_is_verified():
    codex = canonical_skill_identity("codex", "Review Helpers", native_skill_id="skill-42")
    claude = canonical_skill_identity("claude", "Review Helpers", native_skill_id="skill-42")
    assert codex[0] != claude[0]
    assert canonical_skill_identity("codex", "Review Helpers", resource_id="codex.custom-skill.review")[0] == (
        "local-agent-bridge:codex.custom-skill.review"
    )


def test_skill_identity_rejects_unverified_revision_and_invalid_provider():
    with pytest.raises(ValueError, match="SHA-256"):
        canonical_skill_identity("codex", "review", native_skill_id="review", revision="latest")
    with pytest.raises(ValueError, match="provider"):
        canonical_skill_identity("unknown", "review")


@pytest.mark.parametrize(
    ("kind", "expected"),
    [(entry.value, entry.value) for entry in SkillEvidenceKind],
)
def test_normalizer_keeps_evidence_categories_distinct(kind: str, expected: str):
    record = _record(kind)
    observation = normalize_native_skill_record(
        "claude", "env-1", "session-1", record,
        source_key="source", byte_offset=0, raw_line=json.dumps(record).encode() + b"\n",
    )
    assert observation is not None
    assert observation.evidence_kind == expected
    assert observation.attribution_status == AttributionStatus.UNATTRIBUTED.value
    assert observation.skill_id.startswith("claude:native:")
    assert "prompt" not in observation.to_payload()
    assert "source_contents" not in observation.to_payload()


def test_normalizer_ignores_mentions_failed_tool_results_and_unknown_schemas():
    assert normalize_native_skill_record(
        "claude", "env-1", "session-1", {"text": "used Review Helpers"},
        source_key="source", byte_offset=0, raw_line=b"{}\n",
    ) is None
    failed = _record(succeeded=False)
    assert normalize_native_skill_record(
        "claude", "env-1", "session-1", failed,
        source_key="source", byte_offset=0, raw_line=b"{}\n",
    ) is None
    procedure = _record("procedure_execution")
    procedure["skill_evidence"]["skill"].pop("skill_id")
    assert normalize_native_skill_record(
        "claude", "env-1", "session-1", procedure,
        source_key="source", byte_offset=0, raw_line=b"{}\n",
    ) is None


@pytest.mark.parametrize("outcome", ["started", "succeeded", "failed"])
def test_procedure_evidence_preserves_deterministic_outcome(outcome: str):
    record = _record("procedure_execution", succeeded=False)
    record["skill_evidence"]["outcome"] = outcome
    observation = normalize_native_skill_record(
        "codex", "env-1", "session-1", record,
        source_key="source", byte_offset=0, raw_line=json.dumps(record).encode() + b"\n",
    )

    assert observation is not None
    assert observation.procedure_outcome == outcome


def test_historical_skill_revision_is_not_replaced_by_current_package_digest(monkeypatch):
    import agent_continuity.skill_observability as skill_observability

    old_revision = "a" * 64
    current_revision = "b" * 64
    monkeypatch.setattr(
        skill_observability,
        "_packaged_skill_metadata",
        lambda *_: ("codex.custom-skill.review-helpers", current_revision),
    )
    record = _record()
    record["skill_evidence"]["skill"]["resource_id"] = "codex.custom-skill.review-helpers"
    record["skill_evidence"]["revision"] = old_revision
    observation = normalize_native_skill_record(
        "codex", "env-1", "session-1", record,
        source_key="source", byte_offset=0, raw_line=json.dumps(record).encode() + b"\n",
    )

    assert observation is not None
    assert observation.skill_id == "local-agent-bridge:codex.custom-skill.review-helpers"
    assert observation.revision == old_revision


def test_current_packaged_skill_digest_is_not_used_as_historical_revision(monkeypatch):
    import agent_continuity.skill_observability as skill_observability

    monkeypatch.setattr(skill_observability, "_packaged_skill_metadata", lambda *_: ("current-id", "b" * 64))
    record = _record()
    observation = normalize_native_skill_record(
        "codex", "env-1", "session-1", record,
        source_key="source", byte_offset=0, raw_line=json.dumps(record).encode() + b"\n",
    )

    assert observation is not None
    assert observation.revision is None


def test_unresolved_same_name_skills_are_not_merged():
    record = _record()
    record["skill_evidence"]["skill"].pop("skill_id")
    first = normalize_native_skill_record(
        "claude", "env-1", "session-1", record,
        source_key="source-a", byte_offset=0, raw_line=json.dumps(record).encode() + b"\n",
    )
    second = normalize_native_skill_record(
        "claude", "env-1", "session-1", record,
        source_key="source-b", byte_offset=0, raw_line=json.dumps(record).encode() + b"\n",
    )
    assert first is not None and second is not None
    assert first.identity_status == "unresolved"
    assert first.skill_id != second.skill_id


def test_historical_attribution_requires_one_active_exact_identity():
    raw = json.dumps(_record()).encode() + b"\n"
    observation = normalize_native_skill_record(
        "claude", "env-1", "session-1", _record(), source_key="source", byte_offset=0, raw_line=raw,
    )
    assert observation is not None
    exact = attribute_historical_activation(observation, [_activation()])
    assert exact.attribution_status == AttributionStatus.EXACT.value
    assert exact.slot_id == "slot-1"
    assert exact.activation_id == "activation-1"
    assert attribute_historical_activation(observation, []).attribution_status == AttributionStatus.UNATTRIBUTED.value

    competing = _activation(activation_id="activation-2", slot_id="slot-2", sequence=1)
    assert attribute_historical_activation(observation, [_activation(), competing]).attribution_status == (
        AttributionStatus.AMBIGUOUS.value
    )


def test_historical_attribution_ends_when_slot_activates_a_different_session():
    raw = json.dumps(_record()).encode() + b"\n"
    observation = normalize_native_skill_record(
        "claude", "env-1", "session-1", _record(), source_key="source", byte_offset=0, raw_line=raw,
    )
    assert observation is not None
    later = _activation(
        activation_id="activation-2", sequence=2, provider="codex", native_session_id="session-2",
        activated_at="2026-12-01T11:30:00Z",
    )
    assert attribute_historical_activation(observation, [_activation(), later]).attribution_status == (
        AttributionStatus.UNATTRIBUTED.value
    )


def test_historical_event_keeps_prior_activation_after_current_slot_changed():
    record = _record()
    record["timestamp"] = "2026-12-01T11:15:00Z"
    observation = normalize_native_skill_record(
        "claude", "env-1", "session-1", record,
        source_key="source", byte_offset=0, raw_line=json.dumps(record).encode() + b"\n",
    )
    assert observation is not None
    current = _activation(
        activation_id="activation-2", sequence=2, provider="codex", native_session_id="session-2",
        activated_at="2026-12-01T11:30:00Z",
    )

    attributed = attribute_historical_activation(observation, [_activation(), current])

    assert attributed.attribution_status == AttributionStatus.EXACT.value
    assert attributed.activation_id == "activation-1"


def test_jsonl_cursor_advances_only_after_complete_records_and_replay_is_idempotent(tmp_path: Path):
    home = tmp_path / "home"
    materializer = SQLiteMaterializer(home)
    store = SkillObservationStore(materializer)
    source = tmp_path / "session.jsonl"
    complete = json.dumps(_record()).encode() + b"\n"
    source.write_bytes(complete + b'{"partial":')
    first = scan_jsonl_source(
        source,
        provider="claude",
        environment_id="env-1",
        native_session_id="session-1",
        source_key="claude:env-1:session-1:source-hash",
        store=store,
        activations=[_activation()],
    )
    assert first.status == SourceCoverageStatus.PARTIAL.value
    assert first.observations_written == 1
    assert first.cursor_bytes == len(complete)
    source.write_bytes(complete + json.dumps(_record("instruction_read")).encode() + b"\n")
    second = scan_jsonl_source(
        source,
        provider="claude",
        environment_id="env-1",
        native_session_id="session-1",
        source_key="claude:env-1:session-1:source-hash",
        store=store,
        activations=[_activation()],
    )
    assert second.observations_written == 1
    assert second.cursor_bytes == source.stat().st_size
    conn = materializer._connect_ro()
    assert conn is not None
    try:
        rows = conn.execute("SELECT event_id, payload_json FROM activity_events WHERE event_type = ?",
                            ("skill.usage_observed",)).fetchall()
    finally:
        conn.close()
    assert len(rows) == 2
    assert {json.loads(row["payload_json"])["evidence_kind"] for row in rows} == {
        "explicit_activation", "instruction_read",
    }


def test_event_publication_replay_is_deduplicated_without_checksum_conflict(tmp_path: Path):
    record = _record()
    observation = normalize_native_skill_record(
        "claude", "env-1", "session-1", record,
        source_key="source", byte_offset=0, raw_line=json.dumps(record).encode() + b"\n",
    )
    assert observation is not None
    store = SkillObservationStore(SQLiteMaterializer(tmp_path / "home"))
    assert store.publish([observation]) == 1
    assert store.publish([observation]) == 0


def test_jsonl_scanner_stops_before_malformed_or_oversized_record(tmp_path: Path):
    source = tmp_path / "invalid.jsonl"
    source.write_bytes(b"not-json\n" + b"x" * 300_000 + b"\n")
    store = SkillObservationStore(SQLiteMaterializer(tmp_path / "home"))
    result = scan_jsonl_source(
        source, provider="codex", environment_id="env", native_session_id="session",
        source_key="codex:env:session:rollout", store=store, activations=[],
    )
    assert result.status == SourceCoverageStatus.PARTIAL.value
    assert result.cursor_bytes == 0
    assert result.observations_written == 0


def test_jsonl_scanner_does_not_advance_unknown_provider_schema(tmp_path: Path):
    source = tmp_path / "unknown.jsonl"
    source.write_bytes(b'{"type":"message","text":"not a skill evidence contract"}\n')
    store = SkillObservationStore(SQLiteMaterializer(tmp_path / "home"))
    result = scan_jsonl_source(
        source, provider="codex", environment_id="env", native_session_id="session",
        source_key="codex:env:session:rollout", store=store, activations=[],
    )
    assert result.status == SourceCoverageStatus.UNSUPPORTED.value
    assert result.cursor_bytes == 0


def test_activation_identity_reconstructs_gui_transfer_at_event_time():
    activation = _activation()
    activation["activated_at"] = "2026-12-01T12:00:00Z"
    history = [
        ("dispatcher.gui_registered", "2026-12-01T09:00:00Z", {
            "gui_id": "gui-a", "alias": "GUI A",
        }),
        ("dispatcher.gui_registered", "2026-12-01T09:00:01Z", {
            "gui_id": "gui-b", "alias": "GUI B",
        }),
        ("dispatcher.slot_created", "2026-12-01T09:01:00Z", {
            "slot_id": "slot-1", "gui_id": "gui-a", "name": "Reviewer", "agent_number": 2,
        }),
        ("dispatcher.slot_transferred", "2026-12-01T11:00:00Z", {
            "slot_id": "slot-1", "destination_gui_id": "gui-b", "destination_agent_number": 4,
        }),
        ("dispatcher.gui_renamed", "2026-12-01T11:30:00Z", {
            "gui_id": "gui-b", "alias": "GUI B updated",
        }),
    ]

    class _HistoricalIdentityDispatcher:
        def _rows(self, sql, params=()):
            if "FROM agent_slot_activations" in sql:
                return [activation]
            cutoff = params[-1]
            return [
                {"event_type": event_type, "source_timestamp": timestamp,
                 "payload_json": json.dumps(payload)}
                for event_type, timestamp, payload in history
                if timestamp <= cutoff
            ]

    service = SkillObservabilityService(_HistoricalIdentityDispatcher())
    observed = service.activations_for_session("claude", "env-1", "session-1")[0]
    assert observed["slot_id"] == "slot-1"
    assert observed["gui_id"] == "gui-b"
    assert observed["gui_alias"] == "GUI B updated"
    assert observed["agent_name"] == "Reviewer"
    assert observed["agent_number"] == 4
