# LLMD-64 — Skill-usage observability

## Objective

Add a passive, read-only view of skill-use evidence that can be deterministically tied to exact native sessions and historical LLMD activations. This is usage evidence, not a compliance or quality score.

## Evidence model

Accepted evidence categories:

- `explicit_activation`: the provider record identifies a skill activation by canonical skill identity.
- `instruction_read`: the record shows a successful read/delivery of the canonical `SKILL.md` resource.
- `supporting_resource_access`: a successful read of a resource belonging to the canonical skill bundle.
- `procedure_execution`: only when a native record explicitly associates an executed procedure with that skill. Preserve `started`, `succeeded`, and `failed` as separate outcomes only when the source encodes each outcome deterministically; a boolean failure flag without a documented meaning is not evidence of failure.

Do not infer use from a prompt, skill name mention, model prose, a tool call without a successful result, or temporal proximity. Do not infer compliance. Store no prompt, transcript, command, source bytes or secret values.

Packaged resources resolve through the existing `local_agent_bridge` metadata (`resource_id`, resource digest, canonical name) only when the native record contains the same stable resource ID. The current package digest must never replace a historical record's revision; if historical revision is absent, report it as unknown. External resources use a provider-scoped identity only when an explicit native record identifies them. Unresolved identities remain unresolved instead of being merged by display name. Revision is a separate identity attribute; different content digests are not silently collapsed.

## Persistence and recovery

Use versioned normalized events through the existing environment spool and `activity_events`; use existing `scan_state` for source cursors. A source is an exact provider/environment/native-session record stream. Read only complete lines up to a captured bounded file length. Store a cursor only after all corresponding event files have been published. Replaying after a crash is safe because event IDs hash the exact source identity, byte range and normalized evidence. Cursor writes are monotonic under the materializer writer lock. Source truncation/replacement resets the byte offset but does not rewrite prior observations.

Attribute an observation by the event timestamp to exactly one `agent_slot_activations` interval for provider/environment/session. Zero matches is `unattributed`; multiple matches is `ambiguous`; only one match yields `exact` plus immutable slot/activation IDs and observed agent number. Never use the slot's current selected session as historical proof.

## Provider-reader limits

Reuse provider adapters and exact-session readers. Every source reader is read-only, bounded, and reports scanned, unsupported, unavailable, partial, or failed coverage. Unknown record shapes are not events. Provider-specific contracts must be separately documented and version-qualified. Claude transcript internals, Codex rollout schemas, and AGY summary indexes are not treated as stable skill telemetry without explicit evidence.

## CLI

- `llmd skills` queries observations with optional `-g/--gui`, `-n/--agent`, `-p/--provider`, `-s/--skill`, `--since`, `--until`, `--group-by`, and `-j/--json`.
- `llmd skills coverage` reports adapter support, exact source scan boundaries, and gaps without exposing raw record content.
- `llmd skills sync --apply` performs bounded ingestion; omission of `--apply` is a read-only preview. It may only scan sessions already present in historical LLMD activations.

## Implementation sequence

1. Record the evidence contract and LLMD-63/64/65 ownership boundaries.
2. Add typed observations, canonical identity/revision resolution, historical attribution and stable event IDs.
3. Add bounded source-reader protocol, durable cursor reads/writes, safe publication/replay and coverage aggregation.
4. Reuse exact-session provider readers where available; mark unqualified schemas explicitly unsupported.
5. Add query/coverage/sync CLI, JSON/text rendering, help registry and version updates.
6. Add regression tests for evidence distinctions, identity resolution, historical attribution, cursor replay/partial lines, privacy, filters and unsupported coverage.
7. Static-review the task-only diff. Execute test/build validation only after the qualified Toolkit-owned windowless boundary is available.

## Explicit exclusions

No transcript archive, prompt capture, inferred skill-use/compliance, duplicate identity store, provider hook changes, live provider execution, hook activation, production registry mutation, or Toolkit source edits.
