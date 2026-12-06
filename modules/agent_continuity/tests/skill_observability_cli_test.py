from __future__ import annotations

import json
from io import StringIO

from agent_continuity.dispatcher_cli import build_parser
from agent_continuity.skill_observability_cli import handle_skills_command


def test_skills_parser_supports_query_coverage_and_sync_contract():
    parser = build_parser()
    query = parser.parse_args([
        "skills", "-g", "GUI-A", "-n", "3", "-p", "claude", "-s", "review",
        "--since", "2026-12-01T00:00:00Z", "--group-by", "skill", "-j",
    ])
    assert query.command == "skills"
    assert query.gui == "GUI-A"
    assert query.agent == "3"
    assert query.provider == "claude"
    assert query.skill == "review"
    assert query.group_by == "skill"
    assert query.json_output is True

    coverage = parser.parse_args(["skills", "coverage", "-j"])
    assert coverage.skills_action == "coverage"
    assert coverage.json_output is True
    sync = parser.parse_args(["skills", "sync", "--apply"])
    assert sync.skills_action == "sync"
    assert sync.apply is True


class _ReadOnlyMaterializer:
    def _connect_ro(self):
        return None


class _EmptyDispatcher:
    materializer = _ReadOnlyMaterializer()

    def _rows(self, _sql, _params=()):
        return []


def test_sync_reports_unqualified_readers_without_claiming_application():
    args = build_parser().parse_args(["skills", "sync", "--apply", "-j"])
    output = StringIO()
    assert handle_skills_command(args, _EmptyDispatcher(), stream=output) == 0
    result = json.loads(output.getvalue())
    assert result["apply_requested"] is True
    assert result["applied"] is False
    assert result["sources_scanned"] == 0
    assert result["status"] == "no_qualified_native_reader"


def test_read_only_query_does_not_invent_skill_activity():
    args = build_parser().parse_args(["skills", "-j"])
    output = StringIO()
    assert handle_skills_command(args, _EmptyDispatcher(), stream=output) == 0
    assert json.loads(output.getvalue()) == []


def test_skills_cli_pagination_reports_has_more_and_next_cursor():
    rows = [
        {
            "event_id": f"evt-{idx}",
            "provider": "claude",
            "environment_id": "env-1",
            "native_session_id": f"session-{idx}",
            "source_timestamp": f"2026-12-01T12:0{idx}:00Z",
            "observed_timestamp": f"2026-12-01T12:0{idx}:00Z",
            "payload_json": json.dumps({
                "skill_name": "Review Helpers",
                "skill_id": "claude:native:abc",
                "evidence_kind": "explicit_activation",
                "attribution_status": "unattributed",
            }),
        }
        for idx in range(3)
    ]

    class _PagedDispatcher:
        materializer = _ReadOnlyMaterializer()

        def _rows(self, _sql, _params=()):
            return rows

    parser = build_parser()
    page1_out = StringIO()
    args1 = parser.parse_args(["skills", "list", "--limit", "2", "-j"])
    assert handle_skills_command(args1, _PagedDispatcher(), stream=page1_out) == 0
    page1 = json.loads(page1_out.getvalue())
    assert len(page1["items"]) == 2
    assert page1["has_more"] is True
    assert isinstance(page1["next_cursor"], str)

    text_out = StringIO()
    args_text = parser.parse_args(["skills", "list", "--limit", "2"])
    assert handle_skills_command(args_text, _PagedDispatcher(), stream=text_out) == 0
    assert "More results available; pass --cursor" in text_out.getvalue()

    grouped_json_out = StringIO()
    args_grouped_json = parser.parse_args(["skills", "list", "--group-by", "skill", "--limit", "2", "-j"])
    assert handle_skills_command(args_grouped_json, _PagedDispatcher(), stream=grouped_json_out) == 0
    grouped_payload = json.loads(grouped_json_out.getvalue())
    assert grouped_payload["has_more"] is True
    assert isinstance(grouped_payload["next_cursor"], str)
    assert sum(item["observations"] for item in grouped_payload["groups"]) == 2

    grouped_page2_out = StringIO()
    args_grouped_page2 = parser.parse_args([
        "skills", "list", "--group-by", "skill", "--limit", "4", "--cursor", grouped_payload["next_cursor"], "-j",
    ])
    assert handle_skills_command(args_grouped_page2, _PagedDispatcher(), stream=grouped_page2_out) == 0
    grouped_page2 = json.loads(grouped_page2_out.getvalue())
    assert grouped_page2["has_more"] is False
    assert grouped_page2["next_cursor"] is None
    assert sum(item["observations"] for item in grouped_page2["groups"]) == 3

    grouped_text_out = StringIO()
    args_grouped_text = parser.parse_args(["skills", "list", "--group-by", "skill", "--limit", "2"])
    assert handle_skills_command(args_grouped_text, _PagedDispatcher(), stream=grouped_text_out) == 0
    assert "More results available; pass --cursor" in grouped_text_out.getvalue()
