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
