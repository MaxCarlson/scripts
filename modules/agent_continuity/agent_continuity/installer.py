"""Reversible, dry-run-first lifecycle hook configuration for Codex, AGY, and Claude Code."""

from __future__ import annotations

import contextlib
import json
import os
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .errors import ContinuityError, ErrorCode
from .models import Provider

MANAGED_KEY = "agent_continuity"
AGY_MANAGED_KEY = "llmd-agent-notifications"
DEFAULT_CODEX_SHIM_CMD = "agents hook-shim -p codex"
DEFAULT_AGY_SHIM_CMD = "agents hook-shim -p agy"
DEFAULT_CODEX_NOTIFY_CMD = "agents hook-notify -p codex"
DEFAULT_AGY_NOTIFY_CMD = "agents hook-notify -p agy"
DEFAULT_CLAUDE_NOTIFY_CMD = "agents hook-notify -p claude"


def default_provider_config_dir(provider: str, *, home_dir: Path | None = None) -> Path:
    """Return the default user-level directory containing hooks.json for a provider."""
    base = home_dir or Path.home()
    norm = provider.strip().lower()
    if norm == Provider.CODEX.value:
        return base / ".codex"
    if norm == Provider.AGY.value:
        return base / ".gemini" / "config"
    if norm == Provider.CLAUDE.value:
        return base / ".claude"
    raise ContinuityError(ErrorCode.INVALID_INPUT, f"Unsupported provider {provider!r}.")


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".tmp.{os.getpid()}.{secrets.token_hex(4)}")
    try:
        tmp.write_text(content, encoding="utf-8", newline="\n")
        os.replace(tmp, target)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise ContinuityError(
            ErrorCode.METADATA_INACCESSIBLE,
            f"Failed to write hook configuration {target}: {exc}",
            {"path": str(target)},
        ) from exc


def _backup_file(path: Path) -> Path | None:
    if not path.exists():
        return None
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    bak = path.with_name(f"{path.name}.bak.{stamp}")
    if bak.exists():
        bak = path.with_name(f"{path.name}.bak.{stamp}.{secrets.token_hex(2)}")
    _atomic_write_text(bak, path.read_text(encoding="utf-8"))
    return bak


def _load_hooks_json(hooks_path: Path) -> dict[str, Any]:
    if not hooks_path.exists():
        return {}
    try:
        data = json.loads(hooks_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ContinuityError(
            ErrorCode.METADATA_INACCESSIBLE,
            f"Failed to parse existing {hooks_path}: {exc}",
            {"path": str(hooks_path)},
        ) from exc
    if not isinstance(data, dict):
        raise ContinuityError(
            ErrorCode.HOOK_SCHEMA_MISMATCH,
            f"Expected JSON object in {hooks_path}, got {type(data).__name__}.",
        )
    return data


def _is_managed_codex_handler(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    if entry.get("_managed_by") == MANAGED_KEY:
        return True
    cmd = str(entry.get("command") or "")
    if "agent_continuity" in cmd or "hook-shim -p codex" in cmd or "hook-notify -p codex" in cmd:
        return True
    handlers = entry.get("hooks")
    return isinstance(handlers, list) and any(_is_managed_codex_handler(item) for item in handlers)


def _strip_managed_codex_handler(entry: Any) -> tuple[Any | None, bool]:
    if not isinstance(entry, dict):
        return entry, False
    if entry.get("_managed_by") == MANAGED_KEY or _is_managed_codex_handler({
        key: value for key, value in entry.items() if key != "hooks"
    }):
        return None, True
    handlers = entry.get("hooks")
    if not isinstance(handlers, list):
        return entry, False
    kept = []
    changed = False
    for handler in handlers:
        cleaned, removed = _strip_managed_codex_handler(handler)
        changed |= removed
        if cleaned is not None:
            kept.append(cleaned)
    if not changed:
        return entry, False
    if kept:
        return {**entry, "hooks": kept}, True
    if set(entry).issubset({"matcher", "hooks"}):
        return None, True
    return {key: value for key, value in entry.items() if key != "hooks"}, True


def _build_codex_hooks(
    existing: dict[str, Any], shim_command: str, notify_command: str = DEFAULT_CODEX_NOTIFY_CMD
) -> dict[str, Any]:
    updated = dict(existing)
    raw_hooks = updated.get("hooks", {})
    if not isinstance(raw_hooks, dict):
        raise ContinuityError(ErrorCode.HOOK_SCHEMA_MISMATCH, "Codex hooks.json 'hooks' must be an object.")
    hooks = dict(raw_hooks)
    handler = {
        "type": "command",
        "command": shim_command,
        "commandWindows": shim_command,
        "timeout": 10,
        "_managed_by": MANAGED_KEY,
    }
    notification_handler = {
        "type": "command",
        "command": notify_command,
        "commandWindows": notify_command,
        "timeout": 3,
        "_managed_by": MANAGED_KEY,
    }
    managed_events = {
        "SessionStart": ({"hooks": [handler, notification_handler]},),
        "UserPromptSubmit": ({"hooks": [handler, notification_handler]},),
        "Stop": ({"hooks": [handler, notification_handler]},),
        "SessionEnd": ({"hooks": [handler, notification_handler]},),
        "PermissionRequest": ({"hooks": [notification_handler]},),
        # Remove obsolete LLMD attempt-failure hooks without disturbing user hooks.
        "PostModelRequest": (),
    }
    for event_name, entries in managed_events.items():
        current = hooks.get(event_name, [])
        legacy = updated.pop(event_name, [])
        if not isinstance(current, list) or not isinstance(legacy, list):
            raise ContinuityError(ErrorCode.HOOK_SCHEMA_MISMATCH, f"Codex hooks.{event_name} must be an array.")
        items = [*current, *legacy]
        cleaned = []
        for item in items:
            stripped, _ = _strip_managed_codex_handler(item)
            if stripped is not None:
                cleaned.append(stripped)
        cleaned.extend(dict(item) for item in entries)
        if cleaned:
            hooks[event_name] = cleaned
        else:
            hooks.pop(event_name, None)
    updated["hooks"] = hooks
    return updated


def _remove_codex_hooks(existing: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    updated = dict(existing)
    changed = False
    hooks = updated.get("hooks")
    if hooks is not None and not isinstance(hooks, dict):
        raise ContinuityError(ErrorCode.HOOK_SCHEMA_MISMATCH, "Codex hooks.json 'hooks' must be an object.")
    hooks = dict(hooks or {})
    events = ("SessionStart", "UserPromptSubmit", "Stop", "SessionEnd", "PermissionRequest", "PostModelRequest")
    for event_name in events:
        for container, key in ((hooks, event_name), (updated, event_name)):
            current = container.get(key)
            if current is None:
                continue
            if not isinstance(current, list):
                continue
            kept = []
            key_changed = False
            for item in current:
                stripped, removed = _strip_managed_codex_handler(item)
                key_changed |= removed
                if stripped is not None:
                    kept.append(stripped)
            if key_changed:
                changed = True
                if kept:
                    container[key] = kept
                else:
                    container.pop(key, None)
    if hooks:
        updated["hooks"] = hooks
    elif "hooks" in updated:
        updated.pop("hooks", None)
    return updated, changed


def _build_agy_hooks(
    existing: dict[str, Any],
    shim_command: str,
    *,
    include_session_start: bool,
    notify_command: str = DEFAULT_AGY_NOTIFY_CMD,
) -> dict[str, Any]:
    updated, _ = _remove_agy_hooks(existing)
    raw = updated.get(AGY_MANAGED_KEY, {})
    if not isinstance(raw, dict):
        raise ContinuityError(ErrorCode.HOOK_SCHEMA_MISMATCH, f"Antigravity hook {AGY_MANAGED_KEY!r} must be an object.")
    block = dict(raw)
    events = ["PreInvocation", "PostInvocation", "Stop", "PostToolUse"]
    if include_session_start:
        events.insert(0, "SessionStart")

    def managed(command: Any) -> bool:
        return isinstance(command, str) and (
            "hook-notify -p agy" in command or "hook-shim -p agy" in command or "agent_continuity" in command
        )

    for ev in events:
        raw_entries = block.get(ev, [])
        if not isinstance(raw_entries, list):
            raise ContinuityError(ErrorCode.HOOK_SCHEMA_MISMATCH, f"Antigravity hook {AGY_MANAGED_KEY}.{ev} must be an array.")
        if ev == "PostToolUse":
            retained = []
            for entry in raw_entries:
                if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
                    retained.append(entry)
                    continue
                hooks = [item for item in entry["hooks"] if not managed(item.get("command") if isinstance(item, dict) else None)]
                if hooks:
                    retained.append({**entry, "hooks": hooks})
            retained.append({"matcher": ".*", "hooks": [{"type": "command", "command": notify_command, "timeout": 3}]})
            block[ev] = retained
            continue

        retained = [item for item in raw_entries if not (isinstance(item, dict) and managed(item.get("command")))]
        if ev != "PostToolUse":
            retained.append({"type": "command", "command": shim_command, "timeout": 10})
        if ev in {"SessionStart", "PreInvocation", "Stop"}:
            retained.append({"type": "command", "command": notify_command, "timeout": 3})
        block[ev] = retained
    updated[AGY_MANAGED_KEY] = block
    return updated


def _remove_agy_hooks(existing: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    updated = dict(existing)
    changed = False
    for key in (AGY_MANAGED_KEY, MANAGED_KEY):
        raw = updated.get(key)
        if not isinstance(raw, dict):
            continue
        block = dict(raw)
        key_changed = False
        for event_name, entries in list(block.items()):
            if not isinstance(entries, list):
                continue
            kept = []
            for entry in entries:
                if not isinstance(entry, dict):
                    kept.append(entry)
                    continue
                handlers = entry.get("hooks") if isinstance(entry.get("hooks"), list) else None
                if handlers is None:
                    command = str(entry.get("command") or "")
                    if "hook-notify -p agy" in command or "hook-shim -p agy" in command or "agent_continuity" in command:
                        changed = True
                        key_changed = True
                    else:
                        kept.append(entry)
                    continue
                kept_handlers = [item for item in handlers if not (
                    isinstance(item, dict) and any(token in str(item.get("command") or "") for token in (
                        "hook-notify -p agy", "hook-shim -p agy", "agent_continuity"
                    ))
                )]
                changed |= len(kept_handlers) != len(handlers)
                key_changed |= len(kept_handlers) != len(handlers)
                if kept_handlers:
                    kept.append({**entry, "hooks": kept_handlers})
            if kept:
                block[event_name] = kept
            else:
                block.pop(event_name, None)
        if block:
            updated[key] = block
        elif key_changed:
            updated.pop(key, None)
    return updated, changed


def _is_managed_claude_entry(value: Any) -> bool:
    if isinstance(value, dict):
        command = str(value.get("command") or "")
        return "hook-notify -p claude" in command or any(
            _is_managed_claude_entry(item) for item in value.values()
        )
    if isinstance(value, list):
        return any(_is_managed_claude_entry(item) for item in value)
    return False


def _strip_managed_claude_entry(value: Any) -> tuple[Any | None, bool]:
    if not isinstance(value, dict):
        return value, False
    command = str(value.get("command") or "")
    if "hook-notify -p claude" in command:
        return None, True
    handlers = value.get("hooks")
    if not isinstance(handlers, list):
        return value, False
    kept = []
    changed = False
    for handler in handlers:
        cleaned, removed = _strip_managed_claude_entry(handler)
        changed |= removed
        if cleaned is not None:
            kept.append(cleaned)
    if not changed:
        return value, False
    if kept:
        return {**value, "hooks": kept}, True
    if set(value).issubset({"matcher", "hooks"}):
        return None, True
    return {key: item for key, item in value.items() if key != "hooks"}, True


def _claude_hook_entry(command: str, *, matcher: str | None = None) -> dict[str, Any]:
    entry: dict[str, Any] = {"hooks": [{"type": "command", "command": command, "timeout": 3}]}
    if matcher is not None:
        entry["matcher"] = matcher
    return entry


def _build_claude_settings(
    existing: dict[str, Any], notify_command: str = DEFAULT_CLAUDE_NOTIFY_CMD
) -> dict[str, Any]:
    updated = dict(existing)
    current = updated.get("hooks", {})
    if not isinstance(current, dict):
        raise ContinuityError(ErrorCode.HOOK_SCHEMA_MISMATCH, "Claude settings 'hooks' must be a JSON object.")
    hooks = dict(current)
    additions = {
        "SessionStart": [_claude_hook_entry(f"{notify_command} -E SessionStart")],
        "UserPromptSubmit": [_claude_hook_entry(f"{notify_command} -E UserPromptSubmit")],
        "Stop": [_claude_hook_entry(f"{notify_command} -E Stop")],
        "StopFailure": [_claude_hook_entry(f"{notify_command} -E StopFailure")],
        "PermissionRequest": [_claude_hook_entry(f"{notify_command} -E PermissionRequest")],
        "SessionEnd": [_claude_hook_entry(f"{notify_command} -E SessionEnd")],
        "Notification": [
            _claude_hook_entry(f"{notify_command} -E Notification", matcher="permission_prompt"),
            _claude_hook_entry(f"{notify_command} -E Notification", matcher="idle_prompt"),
            _claude_hook_entry(f"{notify_command} -E Notification", matcher="agent_needs_input"),
        ],
    }
    for event_name, entries in additions.items():
        existing_entries = hooks.get(event_name, [])
        if not isinstance(existing_entries, list):
            raise ContinuityError(
                ErrorCode.HOOK_SCHEMA_MISMATCH, f"Claude settings hooks.{event_name} must be an array."
            )
        cleaned_entries = []
        for item in existing_entries:
            cleaned, _ = _strip_managed_claude_entry(item)
            if cleaned is not None:
                cleaned_entries.append(cleaned)
        hooks[event_name] = cleaned_entries + entries
    updated["hooks"] = hooks
    return updated


def _remove_claude_hooks(existing: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    updated = dict(existing)
    current = updated.get("hooks")
    if not isinstance(current, dict):
        return updated, False
    hooks = dict(current)
    changed = False
    for event_name, entries in list(hooks.items()):
        if not isinstance(entries, list):
            continue
        kept = []
        event_changed = False
        for item in entries:
            cleaned, removed = _strip_managed_claude_entry(item)
            event_changed |= removed
            if cleaned is not None:
                kept.append(cleaned)
        changed |= event_changed
        if kept:
            hooks[event_name] = kept
        else:
            hooks.pop(event_name, None)
    if changed:
        if hooks:
            updated["hooks"] = hooks
        else:
            updated.pop("hooks", None)
    return updated, changed


def _hook_config_path(provider: str, config_dir: Path) -> Path:
    return config_dir / ("settings.json" if provider == Provider.CLAUDE.value else "hooks.json")


def _is_installed(provider: str, data: dict[str, Any]) -> bool:
    if provider == Provider.CODEX.value:
        hooks = data.get("hooks", {})
        if not isinstance(hooks, dict):
            return False
        return any(
            isinstance(hooks.get(event), list) and any(_is_managed_codex_handler(item) for item in hooks[event])
            for event in (
                "SessionStart", "UserPromptSubmit", "Stop", "SessionEnd", "PermissionRequest", "PostModelRequest"
            )
        ) or any(
            isinstance(data.get(event), list) and any(_is_managed_codex_handler(item) for item in data[event])
            for event in (
                "SessionStart", "UserPromptSubmit", "Stop", "SessionEnd", "PermissionRequest", "PostModelRequest"
            )
        )
    if provider == Provider.AGY.value:
        _, changed = _remove_agy_hooks(data)
        return changed
    hooks = data.get("hooks", {})
    return isinstance(hooks, dict) and any(_is_managed_claude_entry(entries) for entries in hooks.values())


def inspect_hooks_status(
    provider: str,
    *,
    config_dir: Path | str | None = None,
    home_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Inspect hook installation status and backups without modifying any provider files."""
    norm = provider.strip().lower()
    cfg_dir = Path(config_dir).expanduser().resolve() if config_dir else default_provider_config_dir(
        norm, home_dir=Path(home_dir) if home_dir else None
    )
    hooks_path = _hook_config_path(norm, cfg_dir)
    backups = sorted(str(p) for p in cfg_dir.glob(f"{hooks_path.name}.bak.*")) if cfg_dir.exists() else []

    if not hooks_path.exists():
        installed = False
        unrelated_count = 0
        parse_error = None
    else:
        try:
            data = _load_hooks_json(hooks_path)
            parse_error = None
            installed = _is_installed(norm, data)
            if norm == Provider.CODEX.value:
                hooks = data.get("hooks", {})
                unrelated_count = sum(
                    1
                    for v in hooks.values()
                    if isinstance(v, list) and any(not _is_managed_codex_handler(x) for x in v)
                )
            elif norm == Provider.CLAUDE.value:
                hooks = data.get("hooks", {})
                unrelated_count = (
                    sum(1 for entries in hooks.values() if isinstance(entries, list)
                        for entry in entries if not _is_managed_claude_entry(entry))
                    if isinstance(hooks, dict) else 0
                )
            else:
                unrelated_count = len([k for k in data if k not in {MANAGED_KEY, AGY_MANAGED_KEY}])
        except ContinuityError as exc:
            installed = False
            unrelated_count = 0
            parse_error = exc.message

    legacy_notify = False
    if norm == Provider.CODEX.value:
        cfg_toml = cfg_dir / "config.toml"
        if cfg_toml.exists():
            with contextlib.suppress(OSError):
                legacy_notify = "notify" in cfg_toml.read_text(encoding="utf-8", errors="ignore")

    return {
        "provider": norm,
        "config_dir": str(cfg_dir),
        "hooks_path": str(hooks_path),
        "hooks_file_exists": hooks_path.exists(),
        "installed": installed,
        "unrelated_hooks_present": unrelated_count,
        "legacy_notify_present": legacy_notify,
        "backups": backups,
        "parse_error": parse_error,
    }


def install_hooks(
    provider: str,
    *,
    config_dir: Path | str | None = None,
    shim_command: str | None = None,
    notify_command: str | None = None,
    include_session_start: bool = True,
    apply: bool = False,
) -> dict[str, Any]:
    """Preview or install module-owned hooks into hooks.json with automatic backup."""
    norm = provider.strip().lower()
    cfg_dir = Path(config_dir).expanduser().resolve() if config_dir else default_provider_config_dir(norm)
    hooks_path = _hook_config_path(norm, cfg_dir)
    existing = _load_hooks_json(hooks_path)

    if norm == Provider.CODEX.value:
        cmd = shim_command or DEFAULT_CODEX_SHIM_CMD
        proposed = _build_codex_hooks(existing, cmd, notify_command or DEFAULT_CODEX_NOTIFY_CMD)
    elif norm == Provider.AGY.value:
        cmd = shim_command or DEFAULT_AGY_SHIM_CMD
        proposed = _build_agy_hooks(
            existing, cmd, include_session_start=include_session_start,
            notify_command=notify_command or DEFAULT_AGY_NOTIFY_CMD,
        )
    elif norm == Provider.CLAUDE.value:
        proposed = _build_claude_settings(existing, notify_command or DEFAULT_CLAUDE_NOTIFY_CMD)
    else:
        raise ContinuityError(ErrorCode.INVALID_INPUT, f"Unsupported provider {provider!r}.")

    backup_path: Path | None = None
    if apply:
        backup_path = _backup_file(hooks_path)
        _atomic_write_text(hooks_path, json.dumps(proposed, indent=2, sort_keys=True) + "\n")

    return {
        "action": "hooks.install",
        "provider": norm,
        "applied": apply,
        "hooks_path": str(hooks_path),
        "backup_path": str(backup_path) if backup_path else None,
        "proposed": proposed,
        "summary": (
            f"Installed {norm} hooks at {hooks_path}"
            if apply
            else f"Dry-run: would install {norm} hooks at {hooks_path}"
        ),
    }


def uninstall_hooks(
    provider: str,
    *,
    config_dir: Path | str | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    """Preview or remove only agent_continuity-managed hooks while preserving unrelated hooks."""
    norm = provider.strip().lower()
    cfg_dir = Path(config_dir).expanduser().resolve() if config_dir else default_provider_config_dir(norm)
    hooks_path = _hook_config_path(norm, cfg_dir)
    existing = _load_hooks_json(hooks_path)

    if norm == Provider.CODEX.value:
        proposed, changed = _remove_codex_hooks(existing)
    elif norm == Provider.AGY.value:
        proposed, changed = _remove_agy_hooks(existing)
    elif norm == Provider.CLAUDE.value:
        proposed, changed = _remove_claude_hooks(existing)
    else:
        raise ContinuityError(ErrorCode.INVALID_INPUT, f"Unsupported provider {provider!r}.")

    backup_path: Path | None = None
    if apply and changed:
        backup_path = _backup_file(hooks_path)
        _atomic_write_text(hooks_path, json.dumps(proposed, indent=2, sort_keys=True) + "\n")

    return {
        "action": "hooks.uninstall",
        "provider": norm,
        "applied": apply,
        "changed": changed,
        "hooks_path": str(hooks_path),
        "backup_path": str(backup_path) if backup_path else None,
        "summary": (
            f"Removed agent_continuity {norm} hooks from {hooks_path}"
            if apply and changed
            else f"Dry-run: would remove agent_continuity {norm} hooks from {hooks_path}"
            if changed
            else f"No agent_continuity {norm} hooks installed at {hooks_path}"
        ),
    }


def _strip_managed(norm_provider: str, data: dict[str, Any]) -> dict[str, Any]:
    if norm_provider == Provider.CODEX.value:
        stripped, _ = _remove_codex_hooks(data)
        return stripped
    if norm_provider == Provider.AGY.value:
        stripped, _ = _remove_agy_hooks(data)
        return stripped
    stripped, _ = _remove_claude_hooks(data)
    return stripped


def rollback_hooks(
    provider: str,
    *,
    config_dir: Path | str | None = None,
    backup_path: Path | str | None = None,
    force: bool = False,
    apply: bool = False,
) -> dict[str, Any]:
    """Restore hooks.json from the latest (or specified) backup file."""
    norm = provider.strip().lower()
    cfg_dir = Path(config_dir).expanduser().resolve() if config_dir else default_provider_config_dir(norm)
    hooks_path = _hook_config_path(norm, cfg_dir)

    if backup_path is not None:
        bak = Path(backup_path).expanduser().resolve()
    else:
        candidates = sorted(cfg_dir.glob(f"{hooks_path.name}.bak.*")) if cfg_dir.exists() else []
        if not candidates:
            raise ContinuityError(
                ErrorCode.METADATA_INACCESSIBLE,
                f"No hooks.json backup files found in {cfg_dir}.",
            )
        bak = candidates[-1]

    if not bak.exists():
        raise ContinuityError(ErrorCode.METADATA_INACCESSIBLE, f"Backup file not found: {bak}")

    content = bak.read_text(encoding="utf-8")
    try:
        backup_data = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ContinuityError(
            ErrorCode.METADATA_INACCESSIBLE,
            f"Backup file {bak} contains invalid JSON: {exc}",
        ) from exc
    if not isinstance(backup_data, dict):
        raise ContinuityError(ErrorCode.HOOK_SCHEMA_MISMATCH, f"Backup file {bak} is not a JSON object.")

    if hooks_path.exists() and not force:
        current_data = _load_hooks_json(hooks_path)
        if _strip_managed(norm, current_data) != _strip_managed(norm, backup_data):
            raise ContinuityError(
                ErrorCode.ASSOCIATION_CONFLICT,
                (
                    f"{hooks_path} has unrelated changes made after backup {bak.name}; "
                    "pass --force (-f) to overwrite."
                ),
                {"hooks_path": str(hooks_path), "backup_path": str(bak)},
            )

    if apply:
        _atomic_write_text(hooks_path, content)

    return {
        "action": "hooks.rollback",
        "provider": norm,
        "applied": apply,
        "forced": force,
        "hooks_path": str(hooks_path),
        "restored_from": str(bak),
        "summary": (
            f"Restored {hooks_path} from {bak}"
            if apply
            else f"Dry-run: would restore {hooks_path} from {bak}"
        ),
    }
