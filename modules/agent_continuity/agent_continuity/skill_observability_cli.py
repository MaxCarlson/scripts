"""CLI presentation for passive skill-usage observations and coverage."""

from __future__ import annotations

import json
from collections import Counter
from typing import Any, TextIO

from .skill_observability import SkillObservabilityService


def handle_skills_command(args: Any, dispatcher: Any, *, stream: TextIO) -> int:
    service = SkillObservabilityService(dispatcher)
    action = getattr(args, "skills_action", None) or "list"
    json_output = bool(getattr(args, "json_output", False))

    if action == "coverage":
        result = service.coverage()
        if json_output:
            print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True), file=stream)
        else:
            for provider, entry in result["providers"].items():
                print(f"{provider}: {entry['status']} — {entry['detail']}", file=stream)
            print(f"Indexed sources: {len(result['sources'])}", file=stream)
        return 0

    if action == "sync":
        coverage = service.coverage()
        result = {
            "applied": False,
            "apply_requested": bool(getattr(args, "apply", False)),
            "observations_written": 0,
            "sources_scanned": 0,
            "status": "no_qualified_native_reader",
            "coverage": coverage,
        }
        if json_output:
            print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True), file=stream)
        else:
            mode = "Apply" if result["apply_requested"] else "Preview"
            print(f"{mode}: no native skill records were read or written; current provider schemas are not qualified.", file=stream)
            for provider, entry in coverage["providers"].items():
                print(f"  {provider}: {entry['status']} — {entry['detail']}", file=stream)
        return 0

    filter_kwargs = {
        "gui": getattr(args, "gui", None),
        "agent": getattr(args, "agent", None),
        "provider": getattr(args, "provider", None),
        "skill": getattr(args, "skill", None),
        "since": getattr(args, "since", None),
        "until": getattr(args, "until", None),
    }
    group_by = getattr(args, "group_by", None)
    limit = getattr(args, "limit", None)
    cursor = getattr(args, "cursor", None)
    if group_by:
        keys = {
            "gui": "gui_alias",
            "agent": "agent_name",
            "provider": "provider",
            "skill": "skill_name",
            "day": "source_timestamp",
        }
        counts: Counter[str] = Counter()
        next_cursor = cursor
        has_more = False
        page_cursor = None
        while True:
            page = service.query_page(**filter_kwargs, limit=limit or service.history_page_size, cursor=next_cursor)
            for row in page["items"]:
                value = str(row.get(keys[group_by]) or "unattributed")
                counts[value[:10] if group_by == "day" else value] += 1
            has_more = bool(page["has_more"])
            page_cursor = page["next_cursor"]
            if limit is not None or not page["has_more"]:
                break
            next_cursor = page["next_cursor"]
        rows = []
        groups = [{"group": key, "observations": count} for key, count in sorted(counts.items())]
        if limit is not None or cursor is not None:
            result: Any = {"groups": groups, "has_more": has_more, "next_cursor": page_cursor}
        else:
            result = groups
    elif limit is not None or cursor is not None:
        page = service.query_page(**filter_kwargs, limit=limit or 100, cursor=cursor)
        rows = page["items"]
        result = page
        has_more = page["has_more"]
        page_cursor = page["next_cursor"]
    else:
        rows = service.query(**filter_kwargs)
        result = rows
        has_more = False
        page_cursor = None
    if json_output:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True), file=stream)
    elif group_by:
        group_rows = result["groups"] if isinstance(result, dict) else result
        if not group_rows:
            print("No skill observations match the selected filters.", file=stream)
        else:
            for row in group_rows:
                print(f"{row['group']}: {row['observations']}", file=stream)
            if has_more and page_cursor:
                print(f"More results available; pass --cursor {page_cursor} to continue.", file=stream)
    elif not rows:
        print("No skill observations match the selected filters.", file=stream)
    else:
        for row in rows:
            attribution = row.get("agent_name") or row.get("slot_id") or row.get("attribution_status")
            print(
                f"{row['source_timestamp']}  {row['provider']}  {row['skill_name']}  "
                f"{row['evidence_kind']}  {row['native_session_id']}  {attribution}",
                file=stream,
            )
        if has_more and page_cursor:
            print(f"More results available; pass --cursor {page_cursor} to continue.", file=stream)
    return 0
