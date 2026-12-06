"""Provider-neutral launch-context normalization and destination preview."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ContextItem:
    key: str
    value: Any
    status: str
    reason: str | None = None


@dataclass(frozen=True)
class PortableLaunchContext:
    provider: str | None = None
    repositories: tuple[Mapping[str, Any], ...] = ()
    working_directory: str | None = None
    explicit_directory_override: str | None = None
    authorized_directories: tuple[str, ...] = ()
    runtime_identity: Mapping[str, Any] = field(default_factory=dict)
    workflow_type: str | None = None
    workflow_resource_snapshot: Mapping[str, Any] | None = None
    workflow_custom_instruction_path: str | None = None
    workflow_custom_instruction_paths: tuple[str, ...] = ()
    logical_agent_identity: str | None = None
    terminal_settings: Mapping[str, Any] = field(default_factory=dict)
    instructions: str | None = None
    semantic_settings: Mapping[str, Any] = field(default_factory=dict)
    destination_preferences: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)


_PERMISSION_RANK = {
    "read-only": 0,
    "workspace-write": 1,
    "danger-full-access": 2,
    "full-access": 2,
}


def is_full_commit_object_id(value: Any, object_format: str | None = None) -> bool:
    """Accept only full Git object IDs; Git's supported storage formats use 40 or 64 hex digits."""
    if not isinstance(value, str):
        return False
    expected = {"sha1": 40, "sha256": 64}.get((object_format or "").casefold())
    valid_lengths = {expected} if expected else {40, 64}
    return len(value) in valid_lengths and all(character in "0123456789abcdefABCDEF" for character in value)


def _path_status(path: str, runtime_identity: Mapping[str, Any]) -> tuple[str, str | None]:
    """Check host paths locally; defer WSL path existence to the provider-runtime validator."""
    if runtime_identity.get("runtime_kind") == "wsl":
        return "preserved", "Path identity is retained; existence must be verified inside the selected WSL runtime."
    if Path(path).is_dir():
        return "preserved", None
    return "conflicting", "Recorded path is missing; no substitute will be used."

# These capabilities correspond to managed parser/argv support and CLI-verified domains.
VERIFIED_CAPABILITIES: dict[str, frozenset[str]] = {
    "codex": frozenset({"reasoning_effort", "filesystem", "approval", "search", "additional_directories",
                        "no_alt_screen", "no_daemon", "strict_config"}),
    "agy": frozenset({"reasoning_effort", "additional_directories"}),
    "claude": frozenset({"reasoning_effort", "additional_directories"}),
}

PROPOSED_CODEX_TO_AGY_PERMISSION_CONTRACT: dict[str, dict[str, str]] = {
    "filesystem:workspace-write": {
        "action": "refuse_without_explicit_authorization",
        "reason": "AGY CLI only exposes boolean '--sandbox' and has no verified 'workspace-write' filesystem scope.",
        "proposed_contract": "Require explicit operator authorization for AGY '--sandbox' or destination default mode; never silently drop 'workspace-write'.",
    },
    "approval:on-request": {
        "action": "refuse_without_explicit_authorization",
        "reason": "AGY CLI has no verified '--ask-for-approval on-request' equivalent.",
        "proposed_contract": "Retain Codex or require explicit operator-authorized AGY destination settings.",
    },
}

VERIFIED_REASONING_EFFORT_DOMAINS: dict[str, frozenset[str]] = {
    "codex": frozenset({"low", "medium", "high", "xhigh"}),
    "agy": frozenset({"low", "medium", "high", "xhigh", "max"}),
    "claude": frozenset({"low", "medium", "high", "xhigh", "max"}),
}

VERIFIED_SETTING_CONTRACTS: dict[str, dict[str, dict[str, Any]]] = {
    "codex": {
        "reasoning_effort": {"option": "-c model_reasoning_effort=", "values": sorted(VERIFIED_REASONING_EFFORT_DOMAINS["codex"])},
        "filesystem": {"option": "--sandbox", "values": ["read-only", "workspace-write", "danger-full-access"]},
        "approval": {"option": "--ask-for-approval/--approve-for-me", "values": ["on-request", "never", "auto-review"]},
        "additional_directories": {"option": "--add-dir", "values": "directory_paths"},
    },
    "agy": {
        "reasoning_effort": {"option": "--effort", "values": sorted(VERIFIED_REASONING_EFFORT_DOMAINS["agy"])},
        "additional_directories": {"option": "--add-dir", "values": "directory_paths"},
    },
    "claude": {
        "reasoning_effort": {"option": "--effort", "values": sorted(VERIFIED_REASONING_EFFORT_DOMAINS["claude"])},
        "additional_directories": {"option": "--add-dir", "values": "directory_paths"},
    },
}

MATERIAL_PORTABILITY_KEYS: frozenset[str] = frozenset({
    "filesystem",
    "approval",
    "network",
    "agy_terminal_sandbox",
    "permission_mode",
    "unclassified_permission",
})


def _unsupported_setting_reason(
    key: str,
    value: Any,
    *,
    source_provider: str | None,
    destination_provider: str,
    accepted_destination_defaults: bool = False,
) -> str:
    if accepted_destination_defaults and key in MATERIAL_PORTABILITY_KEYS:
        return (
            f"Explicitly discarded under destination-defaults authorization; "
            f"{destination_provider.upper()} uses its own defaults."
        )
    if key == "agy_terminal_sandbox":
        return (
            "AGY terminal sandbox (--sandbox) is a boolean control and cannot be equated to "
            f"{destination_provider.upper()} permissions; authorize destination defaults (-D/--accept-destination-defaults) "
            "or launch the destination explicitly."
        )
    if key == "permission_mode":
        return (
            f"Claude permission mode ({value!r}) has no verified equivalent in {destination_provider.upper()}; "
            "authorize destination defaults (-D/--accept-destination-defaults) or keep Claude."
        )
    if source_provider == "codex" and destination_provider == "agy":
        if key == "filesystem":
            return (
                "AGY CLI only exposes boolean '--sandbox' and has no verified Codex filesystem scope; "
                "authorize destination defaults (-D/--accept-destination-defaults) or keep Codex."
            )
        if key == "approval":
            return (
                "AGY CLI has no verified '--ask-for-approval' equivalent; "
                "authorize destination defaults (-D/--accept-destination-defaults) or keep Codex."
            )
    if key == "unclassified_permission":
        return (
            f"Source configuration or native options ({value!r}) have unknown or security-sensitive permission effects "
            f"that cannot be verified for {destination_provider.upper()}; authorize destination defaults "
            "(-D/--accept-destination-defaults) to discard them."
        )
    if key in MATERIAL_PORTABILITY_KEYS:
        return (
            f"Material {key} setting ({value!r}) is not supported by {destination_provider.upper()}; "
            "authorize destination defaults (-D/--accept-destination-defaults) to proceed with destination defaults."
        )
    return f"Non-material source setting {key!r} is unsupported by {destination_provider.upper()} and will be discarded."

def _directory_values(settings: Mapping[str, Any], primary: str, fallback: str) -> list[str]:
    raw = settings.get(primary, settings.get(fallback, []))
    if raw is None:
        return []
    paths = [raw] if isinstance(raw, str) else raw
    unique: list[str] = []
    seen: set[str] = set()
    for path in paths:
        value = str(path)
        if value not in seen:
            unique.append(value)
            seen.add(value)
    return unique


def provider_settings_argv(provider: str, settings: Mapping[str, Any]) -> list[str]:
    """Encode already-validated settings for the same provider; never copy raw argv."""
    values: dict[str, Any] = dict(settings)
    argv: list[str] = []
    if provider == "codex":
        for keys, option in (("sandbox", "--sandbox"), ("approval_policy", "--ask-for-approval"),
                             ("model", "--model"), ("profile provider_profile", "--profile")):
            key = next((candidate for candidate in keys.split() if values.get(candidate) is not None), None)
            if key:
                argv.extend((option, str(values[key])))
        if values.get("reasoning_effort"):
            argv.extend(("--config", f"model_reasoning_effort={values['reasoning_effort']}"))
        if values.get("search"):
            argv.append("--search")
        for path in _directory_values(values, "add_dirs", "additional_directories"):
            argv.extend(("--add-dir", path))
        for key, option in (("enabled_features", "--enable"), ("disabled_features", "--disable")):
            for value in values.get(key, []):
                argv.extend((option, str(value)))
        for key, option in (("no_alt_screen", "--no-alt-screen"),
                            ("no_daemon", "--no-daemon"), ("strict_config", "--strict-config"),
                            ("auto_approval", "--approve-for-me")):
            if values.get(key):
                argv.append(option)
    elif provider == "claude":
        for keys, option in (("model", "--model"), ("effort reasoning_effort", "--effort"),
                             ("permission_mode", "--permission-mode"), ("provider_profile agent", "--agent")):
            key = next((candidate for candidate in keys.split() if values.get(candidate) is not None), None)
            if key:
                argv.extend((option, str(values[key])))
        for path in _directory_values(values, "add_dirs", "additional_directories"):
            argv.extend(("--add-dir", path))
    elif provider == "agy":
        for keys, option in (("model", "--model"), ("effort reasoning_effort", "--effort"),
                             ("agent provider_profile", "--agent")):
            key = next((candidate for candidate in keys.split() if values.get(candidate) is not None), None)
            if key:
                argv.extend((option, str(values[key])))
        if values.get("sandbox") is True:
            argv.append("--sandbox")
        for path in _directory_values(values, "additional_directories", "add_dirs"):
            argv.extend(("--add-dir", path))
    return argv


def resolve_portable_launch_context(
    source: Mapping[str, Any], destination_provider: str, *,
    capabilities: Mapping[str, set[str] | frozenset[str]] | None = None,
    destination_runtime: Mapping[str, Any] | None = None,
    accept_destination_defaults: bool = False,
) -> tuple[PortableLaunchContext, list[ContextItem]]:
    """Normalize safe context while retaining unsupported/conflicting items in preview."""
    provider = destination_provider.casefold()
    source_provider = source.get("provider")
    supported = (capabilities or {}).get(provider, frozenset())
    repositories: list[dict[str, Any]] = []
    invalid_commits: list[Any] = []
    for repository in source.get("repositories", ()):
        if not isinstance(repository, Mapping):
            continue
        normalized = dict(repository)
        commit = normalized.get("commit")
        if commit is not None and not is_full_commit_object_id(commit, normalized.get("object_format")):
            invalid_commits.append(commit)
            normalized.pop("commit", None)
        repositories.append(normalized)
    context = PortableLaunchContext(
        provider=source.get("provider"),
        repositories=tuple(repositories),
        working_directory=source.get("working_directory"),
        explicit_directory_override=source.get("explicit_directory_override"),
        authorized_directories=tuple(source.get("authorized_directories", ())),
        runtime_identity=dict(source.get("runtime_identity", {})),
        workflow_type=source.get("workflow_type"),
        workflow_resource_snapshot=(dict(source["workflow_resource_snapshot"])
                                    if isinstance(source.get("workflow_resource_snapshot"), Mapping) else None),
        workflow_custom_instruction_path=source.get("workflow_custom_instruction_path"),
        workflow_custom_instruction_paths=tuple(
            str(path) for path in source.get("workflow_custom_instruction_paths", ())
            if isinstance(path, str) and path
        ) or tuple(
            str(resource["path"]) for resource in (source.get("workflow_resource_snapshot") or {}).get("resources", ())
            if isinstance(resource, Mapping) and resource.get("path")
            and (str(resource.get("id", "")).startswith("custom:")
                 or resource.get("kind") == "custom_file")
        ),
        logical_agent_identity=source.get("logical_agent_identity"),
        terminal_settings=dict(source.get("terminal_settings", {})),
        instructions=source.get("instructions"),
        semantic_settings=dict(source.get("semantic_settings", {})),
        destination_preferences=dict(source.get("destination_preferences", {})),
    )
    items: list[ContextItem] = []
    for repo in context.repositories:
        path = repo.get("worktree") or repo.get("root")
        if path:
            status, reason = _path_status(str(path), context.runtime_identity)
            items.append(ContextItem("repository", dict(repo), status, reason))
        else:
            items.append(ContextItem("repository", dict(repo), "preserved"))
    for commit in invalid_commits:
        items.append(ContextItem(
            "repository_commit", commit, "unsupported",
            "Stored value is not a full Git commit object ID; it was omitted from portable identity metadata.",
        ))
    for directory in context.authorized_directories:
        status, reason = _path_status(directory, context.runtime_identity)
        items.append(ContextItem("authorized_directory", directory, status, reason))
    discarded_keys: set[str] = set()
    for key, value in context.semantic_settings.items():
        if key not in supported:
            is_material = key in MATERIAL_PORTABILITY_KEYS
            authorized_discard = accept_destination_defaults and is_material
            status = "discarded" if authorized_discard else "unsupported"
            reason = _unsupported_setting_reason(
                key,
                value,
                source_provider=source_provider,
                destination_provider=provider,
                accepted_destination_defaults=authorized_discard,
            )
            items.append(ContextItem(key, value, status, reason))
            if authorized_discard:
                discarded_keys.add(key)
            continue
        if key == "reasoning_effort":
            domain = VERIFIED_REASONING_EFFORT_DOMAINS.get(provider)
            if domain is not None and (not isinstance(value, str) or value not in domain):
                items.append(ContextItem(
                    key,
                    value,
                    "unsupported",
                    f"Reasoning effort value {value!r} is not in {provider.upper()}'s verified value domain "
                    f"({', '.join(sorted(domain))}); translation was withheld.",
                ))
                continue
        if key == "approval" and (not isinstance(value, str) or value not in {"on-request", "never", "auto-review"}):
            items.append(ContextItem(
                key, value, "unsupported", "Approval policy value has no verified portable mapping."
            ))
            continue
        if key == "filesystem":
            if not isinstance(value, str) or value not in _PERMISSION_RANK:
                items.append(ContextItem(
                    key, value, "unsupported", "Filesystem setting has no verified portable permission mapping."
                ))
                continue
            target = source.get("destination_filesystem")
            if isinstance(target, str) and target in _PERMISSION_RANK and _PERMISSION_RANK[target] > _PERMISSION_RANK[value]:
                items.append(ContextItem(key, value, "conflicting", "Destination permission would broaden filesystem access."))
                continue
        items.append(ContextItem(key, value, "translated" if source_provider != provider else "preserved"))
    if discarded_keys:
        context = PortableLaunchContext(
            provider=context.provider,
            repositories=context.repositories,
            working_directory=context.working_directory,
            explicit_directory_override=context.explicit_directory_override,
            authorized_directories=context.authorized_directories,
            runtime_identity=context.runtime_identity,
            workflow_type=context.workflow_type,
            workflow_resource_snapshot=context.workflow_resource_snapshot,
            workflow_custom_instruction_path=context.workflow_custom_instruction_path,
            workflow_custom_instruction_paths=context.workflow_custom_instruction_paths,
            logical_agent_identity=context.logical_agent_identity,
            terminal_settings=context.terminal_settings,
            instructions=context.instructions,
            semantic_settings={k: v for k, v in context.semantic_settings.items() if k not in discarded_keys},
            destination_preferences=context.destination_preferences,
        )
    if context.working_directory:
        status, reason = _path_status(context.working_directory, context.runtime_identity)
        items.append(ContextItem("working_directory", context.working_directory, status, reason))
    if context.explicit_directory_override:
        status, reason = _path_status(context.explicit_directory_override, context.runtime_identity)
        items.append(ContextItem("explicit_directory_override", context.explicit_directory_override, status, reason))
    if context.workflow_type:
        items.append(ContextItem("workflow_type", context.workflow_type, "preserved"))
    if context.logical_agent_identity:
        items.append(ContextItem("logical_agent_identity", context.logical_agent_identity, "preserved"))
    for key, value in context.terminal_settings.items():
        status = "preserved" if key in supported else "unsupported"
        reason = None if status == "preserved" else "Destination terminal setting is not verified."
        items.append(ContextItem(f"terminal:{key}", value, status, reason))
    if context.workflow_resource_snapshot:
        items.append(ContextItem(
            "workflow_resource_snapshot", dict(context.workflow_resource_snapshot), "restored",
            "Resource identities and digests are retained; provider-loaded context and resume persistence are unverified.",
        ))
    instruction_paths = context.workflow_custom_instruction_paths or (
        (context.workflow_custom_instruction_path,) if context.workflow_custom_instruction_path else ()
    )
    snapshot_custom_resources = [
        resource for resource in (context.workflow_resource_snapshot or {}).get("resources", ())
        if isinstance(resource, Mapping)
        and (resource.get("kind") == "custom_file" or str(resource.get("id", "")).startswith("custom:"))
    ]
    for path in instruction_paths:
        try:
            raw = Path(path).read_bytes()
        except OSError:
            raw = None
        matching = next((resource for resource in snapshot_custom_resources
                         if resource.get("path") and str(resource["path"]) == path), None)
        if matching is None and len(instruction_paths) == len(snapshot_custom_resources) == 1:
            # Schema-v1 metadata stored one legacy path outside the resource descriptor.
            matching = snapshot_custom_resources[0]
        if raw is None:
            status = "conflicting"
            reason = "Custom instruction source is missing or unreadable; no replacement will be used."
        elif matching and matching.get("sha256") != hashlib.sha256(raw).hexdigest():
            status = "conflicting"
            reason = "Custom instruction bytes changed since the session snapshot; explicit replacement is required."
        else:
            status = "preserved"
            reason = None
        items.append(ContextItem("workflow_custom_instruction_path", path, status, reason))
    if destination_runtime and context.runtime_identity:
        for key in ("runtime_kind", "distro", "environment_id"):
            expected = context.runtime_identity.get(key)
            actual = destination_runtime.get(key)
            if expected is not None and actual is not None and expected != actual:
                items.append(ContextItem("runtime_identity", dict(context.runtime_identity), "conflicting", f"Destination {key} differs from source identity."))
                break
        else:
            items.append(ContextItem("runtime_identity", dict(context.runtime_identity), "preserved"))
    if context.instructions:
        items.append(ContextItem("instructions", context.instructions, "preserved"))
    if context.destination_preferences.get(provider):
        items.append(ContextItem("destination_preferences", dict(context.destination_preferences[provider]), "restored"))
    return context, items
