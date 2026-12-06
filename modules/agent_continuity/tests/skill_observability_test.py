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
            cutoff = params[5]
            return [
                {
                    "event_id": f"evt-{idx}",
                    "event_type": event_type,
                    "source_timestamp": timestamp,
                    "payload_json": json.dumps(payload),
                }
                for idx, (event_type, timestamp, payload) in enumerate(history)
                if timestamp <= cutoff
            ]

    service = SkillObservabilityService(_HistoricalIdentityDispatcher())
    observed = service.activations_for_session("claude", "env-1", "session-1")[0]
    assert observed["slot_id"] == "slot-1"
    assert observed["gui_id"] == "gui-b"
    assert observed["gui_alias"] == "GUI B updated"
    assert observed["agent_name"] == "Reviewer"
    assert observed["agent_number"] == 4


def test_packaged_skill_identity_does_not_read_skill_body_and_preserves_revision(tmp_path: Path, monkeypatch):
    import importlib

    skill_dir = tmp_path / "review-helpers"
    skill_dir.mkdir()
    # Intentionally omit SKILL.md and fail if Path.read_bytes is ever called.
    def _forbid_read_bytes(self: Path) -> bytes:
        raise AssertionError(f"must not read skill body: {self}")

    monkeypatch.setattr(Path, "read_bytes", _forbid_read_bytes)
    workflow_install = importlib.import_module("local_agent_bridge.setup.workflow_install")
    monkeypatch.setattr(workflow_install, "custom_skill_sources", lambda: {"Review Helpers": skill_dir})
    monkeypatch.setattr(
        workflow_install,
        "custom_skill_resource_id",
        lambda provider, name: f"{provider}.custom-skill.review-helpers",
    )

    historical_revision = "c" * 64
    record = _record()
    record["skill_evidence"]["skill"].pop("skill_id")
    record["skill_evidence"]["skill"]["resource_id"] = "codex.custom-skill.review-helpers"
    record["skill_evidence"]["revision"] = historical_revision

    observation = normalize_native_skill_record(
        "codex", "env-1", "session-1", record,
        source_key="source", byte_offset=0, raw_line=json.dumps(record).encode() + b"\n",
    )
    assert observation is not None
    assert observation.identity_status == "resolved"
    assert observation.skill_id == "local-agent-bridge:codex.custom-skill.review-helpers"
    assert observation.revision == historical_revision


def test_jsonl_scanner_stops_before_malformed_declared_schema_record_and_recovers_on_replay(tmp_path: Path):
    home = tmp_path / "home"
    materializer = SQLiteMaterializer(home)
    store = SkillObservationStore(materializer)
    source = tmp_path / "declared-malformed.jsonl"

    first_valid = _record("explicit_activation")
    first_valid["timestamp"] = "2026-12-01T12:00:00Z"
    malformed = _record("instruction_read")
    malformed["timestamp"] = "not-a-timestamp"
    third_valid = _record("supporting_resource_access")
    third_valid["timestamp"] = "2026-12-01T12:05:00Z"

    first_bytes = json.dumps(first_valid).encode() + b"\n"
    malformed_bytes = json.dumps(malformed).encode() + b"\n"
    third_bytes = json.dumps(third_valid).encode() + b"\n"
    source.write_bytes(first_bytes + malformed_bytes + third_bytes)

    first_scan = scan_jsonl_source(
        source,
        provider="claude",
        environment_id="env-1",
        native_session_id="session-1",
        source_key="claude:env-1:session-1:rollout",
        store=store,
        activations=[_activation()],
    )
    assert first_scan.status == SourceCoverageStatus.PARTIAL.value
    assert first_scan.observations_written == 1
    assert first_scan.cursor_bytes == len(first_bytes)
    assert "malformed" in first_scan.detail.lower()

    # Repair the malformed declared-schema record in place and replay from cursor.
    repaired = _record("instruction_read")
    repaired["timestamp"] = "2026-12-01T12:02:00Z"
    source.write_bytes(first_bytes + json.dumps(repaired).encode() + b"\n" + third_bytes)

    second_scan = scan_jsonl_source(
        source,
        provider="claude",
        environment_id="env-1",
        native_session_id="session-1",
        source_key="claude:env-1:session-1:rollout",
        store=store,
        activations=[_activation()],
    )
    assert second_scan.status == SourceCoverageStatus.SCANNED.value
    assert second_scan.observations_written == 2
    assert second_scan.cursor_bytes == source.stat().st_size

    conn = materializer._connect_ro()
    assert conn is not None
    try:
        rows = conn.execute(
            "SELECT payload_json FROM activity_events WHERE event_type = 'skill.usage_observed' "
            "ORDER BY source_timestamp, event_id"
        ).fetchall()
    finally:
        conn.close()
    assert [json.loads(row["payload_json"])["evidence_kind"] for row in rows] == [
        "explicit_activation",
        "instruction_read",
        "supporting_resource_access",
    ]


def test_historical_slot_identities_bounded_single_pass_large_history(tmp_path: Path):
    from agent_continuity.dispatcher import DispatcherService

    home = tmp_path / "home"
    materializer = SQLiteMaterializer(home)
    dispatcher = DispatcherService(home_dir=home)
    # Seed 1,200 lifecycle events across multiple pages plus 2 activations on the same session.
    conn = materializer._connect_rw()
    try:
        with conn:
            conn.execute(
                "INSERT INTO dispatcher_gui_conversations("
                "gui_id, alias, alias_key, status, created_at, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?)",
                ("gui-b", "GUI B", "gui b", "active", "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z"),
            )
            conn.execute(
                "INSERT INTO agent_slots("
                "slot_id, gui_id, name, name_key, state, agent_number, created_at, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("slot-1", "gui-b", "Worker", "worker", "active", 7, "2026-12-01T00:01:00Z", "2026-12-01T00:15:00Z"),
            )
            conn.execute(
                "INSERT INTO agent_slot_activations("
                "activation_id, slot_id, sequence, provider, environment_id, native_session_id, provenance, activated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("act-1", "slot-1", 1, "claude", "env-1", "session-1", "test", "2026-12-01T00:05:00Z"),
            )
            conn.execute(
                "INSERT INTO agent_slot_activations("
                "activation_id, slot_id, sequence, provider, environment_id, native_session_id, provenance, activated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("act-2", "slot-1", 2, "claude", "env-1", "session-1", "test", "2026-12-01T00:25:00Z"),
            )
            events = [
                ("e-gui-a", "dispatcher.gui_registered", "2026-12-01T00:00:00Z", {"gui_id": "gui-a", "alias": "GUI A"}),
                ("e-gui-b", "dispatcher.gui_registered", "2026-12-01T00:00:01Z", {"gui_id": "gui-b", "alias": "GUI B"}),
                ("e-slot-create", "dispatcher.slot_created", "2026-12-01T00:01:00Z",
                 {"slot_id": "slot-1", "gui_id": "gui-a", "name": "Worker", "agent_number": 1}),
                ("e-slot-xfer", "dispatcher.slot_transferred", "2026-12-01T00:15:00Z",
                 {"slot_id": "slot-1", "destination_gui_id": "gui-b", "destination_agent_number": 7}),
                ("e-gui-rename", "dispatcher.gui_renamed", "2026-12-01T00:20:00Z",
                 {"gui_id": "gui-b", "alias": "GUI B Renamed"}),
            ]
            for idx in range(1200):
                minute = idx // 60
                second = idx % 60
                events.append((
                    f"e-pad-{idx:04d}",
                    "dispatcher.gui_renamed",
                    f"2026-12-01T00:{minute:02d}:{second:02d}Z",
                    {"gui_id": f"other-gui-{idx % 10}", "alias": f"Other {idx}"},
                ))
            conn.executemany(
                "INSERT INTO activity_events("
                "event_id, event_type, source_timestamp, observed_timestamp, payload_json"
                ") VALUES (?, ?, ?, ?, ?)",
                [(eid, etype, ts, ts, json.dumps(payload)) for eid, etype, ts, payload in events],
            )
    finally:
        conn.close()

    history_queries: list[int] = []
    original_rows = dispatcher._rows

    def _spied_rows(sql: str, params: tuple = ()):
        rows = original_rows(sql, params)
        if "FROM activity_events" in sql:
            assert "LIMIT ?" in sql
            history_queries.append(len(rows))
        return rows

    dispatcher._rows = _spied_rows  # type: ignore[method-assign]
    service = SkillObservabilityService(dispatcher, history_page_size=250)
    activations = service.activations_for_session("claude", "env-1", "session-1")
    assert len(activations) == 2
    assert activations[0]["gui_id"] == "gui-a"
    assert activations[0]["gui_alias"] == "GUI A"
    assert activations[0]["agent_number"] == 1
    assert activations[1]["gui_id"] == "gui-b"
    assert activations[1]["gui_alias"] == "GUI B Renamed"
    assert activations[1]["agent_number"] == 7
    # Single-pass bounded pagination: 1205 events <= 00:25:00Z in pages of 250 -> 5 queries, not 2 * 5!
    assert all(count <= 250 for count in history_queries)
    assert len(history_queries) == 5


def test_query_page_deterministic_pagination_and_large_history(tmp_path: Path):
    from agent_continuity.dispatcher import DispatcherService

    home = tmp_path / "home"
    materializer = SQLiteMaterializer(home)
    store = SkillObservationStore(materializer)
    dispatcher = DispatcherService(home_dir=home)

    observations = []
    for idx in range(150):
        record = _record("explicit_activation")
        minute = idx // 60
        second = idx % 60
        record["timestamp"] = f"2026-12-01T01:{minute:02d}:{second:02d}Z"
        obs = normalize_native_skill_record(
            "claude", "env-1", f"session-{idx}", record,
            source_key="source", byte_offset=idx, raw_line=f"{idx}\n".encode(),
        )
        assert obs is not None
        observations.append(obs)
    assert store.publish(observations) == 150

    service = SkillObservabilityService(dispatcher, history_page_size=40)
    collected_ids: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        page = service.query_page(limit=37, cursor=cursor)
        pages += 1
        assert len(page["items"]) <= 37
        collected_ids.extend(item["event_id"] for item in page["items"])
        if not page["has_more"]:
            assert page["next_cursor"] is None
            break
        assert isinstance(page["next_cursor"], str)
        cursor = page["next_cursor"]

    assert pages == 5  # 37 + 37 + 37 + 37 + 2 = 150
    assert len(collected_ids) == 150
    assert len(set(collected_ids)) == 150
    assert collected_ids == [item["event_id"] for item in service.query()]

    with pytest.raises(ValueError, match="limit"):
        service.query_page(limit=0)
    with pytest.raises(ValueError, match="cursor"):
        service.query_page(cursor="not-valid-base64!")


@pytest.mark.parametrize(
    "bad_modifier",
    [
        lambda rec: rec["skill_evidence"].update({"kind": "procedure_execution", "outcome": "bogus"}),
        lambda rec: (rec["skill_evidence"].update({"kind": "procedure_execution"}), rec["skill_evidence"].pop("succeeded", None)),
        lambda rec: rec["skill_evidence"].update({"succeeded": "yes"}),
        lambda rec: rec["skill_evidence"].pop("succeeded", None),
    ],
)
def test_scanner_stops_before_invalid_outcome_or_succeeded_declared_schema_record(tmp_path: Path, bad_modifier):
    from agent_continuity.dispatcher import DispatcherService
    from agent_continuity.service import ContinuityService

    transcript = tmp_path / "session.jsonl"
    valid_line = json.dumps(_record()).encode("utf-8") + b"\n"
    bad_record = _record()
    bad_modifier(bad_record)
    bad_line = json.dumps(bad_record).encode("utf-8") + b"\n"
    transcript.write_bytes(valid_line + bad_line)

    dispatcher = DispatcherService(ContinuityService(tmp_path / "registry"))
    store = SkillObservationStore(dispatcher.materializer)
    service = SkillObservabilityService(dispatcher)
    coverage = scan_jsonl_source(
        transcript,
        provider="claude",
        environment_id="env-1",
        native_session_id="session-1",
        source_key="source-1",
        store=store,
        activations=[],
    )
    assert coverage.status == SourceCoverageStatus.PARTIAL.value
    assert coverage.cursor_bytes == len(valid_line)
    assert coverage.observations_written == 1
    assert len(service.query()) == 1

    # Repairing the invalid record recovers cleanly from the preserved offset.
    repaired_rec = _record()
    repaired_rec["skill_evidence"]["skill"]["name"] = "repaired-skill"
    repaired_rec["timestamp"] = "2026-12-01T12:02:00Z"
    repaired_line = json.dumps(repaired_rec).encode("utf-8") + b"\n"
    transcript.write_bytes(valid_line + repaired_line)
    replay = scan_jsonl_source(
        transcript,
        provider="claude",
        environment_id="env-1",
        native_session_id="session-1",
        source_key="source-1",
        store=store,
        activations=[],
    )
    assert replay.status == SourceCoverageStatus.SCANNED.value
    assert replay.cursor_bytes == len(valid_line) + len(repaired_line)
    assert {row["skill_name"] for row in service.query()} == {"Review Helpers", "repaired-skill"}
