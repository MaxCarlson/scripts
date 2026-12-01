# Shared provider-event and managed-hook contract

**Status:** integration contract for Agent-Environment and messaging owners; observational schema is documented here, while LLMD-65 delivery remains owned by Agent #3. No second inbox or message-delivery implementation is introduced by this document.

## Provider observation interface

Provider hooks normalize bounded native metadata into a versioned `ProviderObservationEvent`. The event is immutable and carries exact LLMD provenance so consumers can order and reject stale observations:

```json
{
  "schema_version": 1,
  "event_id": "provider-event-unique-id",
  "family": "agent.lifecycle",
  "provider": "codex|agy|claude",
  "native_event": "provider-defined-hook-name",
  "occurred_at": "UTC RFC3339 timestamp",
  "recipient": {
    "slot_id": "LLMD slot id",
    "environment_id": "exact environment id",
    "native_session_id": "exact provider session id",
    "activation_id": "current activation id",
    "activation_sequence": 1
  },
  "observation": {
    "status": "allow-listed family-specific enum"
  }
}
```

The event ID is stable for provider retries of one native hook invocation where the provider supplies a unique invocation ID; otherwise the adapter derives a bounded idempotency key from exact provenance, native event, and timestamp. It must not coalesce different activation sequences. The broker revalidates the full recipient tuple against the current registry before accepting the event. Missing, ambiguous, stale, or changed identities are dropped without fallback to GUI alias or agent name.

The `agent.lifecycle` observation family is restricted to lifecycle values already accepted by LLMD-63: `response_finished`, `awaiting_input`, `approval_required`, `execution_failure`, `session_exit`, and `resumed`. Providers emit only states supported by their native contracts; uncertain response completion stays `response_finished` with an explicit uncertain-input label. An observer never infers approval or session exit from a generic stop event.

The `skill.observation` family is for LLMD-64 passive telemetry. It may contain only an allow-listed skill identifier, a bounded decision/result enum, and exact recipient provenance. It excludes skill instructions or body text, prompt/transcript content, tool arguments, absolute paths, permission payloads, and secrets. The event is append-only telemetry; consuming it cannot run a skill or change provider state.

Observational events may be consumed by notification rendering and passive telemetry only. Their schema has no message body, injection action, permission mutation, or provider command field. Implementations must route observers through read-only interfaces and reject unknown fields rather than forwarding provider payloads wholesale.

## LLMD-65 message delivery boundary

Message delivery is a separate authorized command interface owned by Agent #3. It must not be represented as a `ProviderObservationEvent`, emitted to the notification broker, or made available to the LLMD-63/64 consumers. Reuse Agent #3's `queued_deliveries_for_slot` and queue records; do not add another inbox, table, spool, or delivery CLI here.

The AGY messaging hook may ask `queued_deliveries_for_slot` for work only after the hook adapter has resolved the exact current recipient. The interface contract is:

1. Inputs bind `slot_id`, provider, environment ID, native session ID, activation ID, and activation sequence. Alias/name matching is insufficient. The implementation compares every value with the latest active LLMD registry row.
2. Candidate selection and claiming are one atomic operation. A successful return owns an exclusive, expiring claim identified by an opaque claim ID; concurrent hook calls cannot receive the same unexpired claim.
3. Immediately before injection, revalidate the complete recipient tuple against the latest registry and the current native hook context. If any component changed, release the claim without injection.
4. Record `delivered` only after the provider confirms acceptance. A confirmed pre-injection rejection may release the claim for retry. If injection may have occurred but acknowledgement is missing or ambiguous, mark the delivery `uncertain`; lease expiry must not turn it back into an automatically injectable queued item.
5. Retry an `uncertain` item only after explicit reconciliation proves it was not injected or an operator authorizes a deliberate retry. This prevents duplicate prompt injection after a timeout.

The concrete method signature, transaction boundary, claim lease, and state-transition names must be agreed with Agent #3 before wiring the hook. The requirements above constrain that existing owner interface; they do not assert that those details are already implemented.

## Agent-Environment managed-hook contract

`local_agent_bridge` owns provider configuration distribution. Its managed-resource lifecycle must preview, apply, record ownership/backup, detect drift, and remove only the LLMD-owned fragment for each provider. The hook adapter and normalization implementation remain in Agent Continuity; no provider's unrelated hook or settings entry may be replaced.

| Provider | Managed configuration | Observer events | Required hook-context checks |
| --- | --- | --- | --- |
| Codex | `%CODEX_HOME%\hooks.json`, default `%USERPROFILE%\.codex\hooks.json` | Existing Agent Continuity notification adapter's documented lifecycle events | `agents` resolves to the intended Windows executable; hook trust is reviewed in `/hooks`; the sandbox can read the LLMD registry/token and reach loopback. |
| Antigravity | `%USERPROFILE%\.gemini\config\hooks.json` | `SessionStart`, `PreInvocation`, failed `PostToolUse`, and the qualified `Stop` evidence described in [agent-lifecycle-notifications.md](agent-lifecycle-notifications.md) | Hook trust is reviewed in `/hooks`; the command resolves in AGY's environment; registry/token access and loopback are verified. No approval or session-end event is fabricated. |
| Claude Code | `%CLAUDE_CONFIG_DIR%\settings.json`, default `%USERPROFILE%\.claude\settings.json` | Native lifecycle/permission/notification events described in [agent-lifecycle-notifications.md](agent-lifecycle-notifications.md) | User-scope settings are merged without replacing unrelated hooks; managed command is trusted and can read the LLMD registry/token and reach loopback. |

The managed resource should invoke the existing bounded `agents hook-notify -p <provider>` observer adapter for notification events. Its contract is fail-open, bounded input/time, metadata-only, and silent to provider control output. Agent #3's AGY message-injection command, when authorized and implemented, is a separate hook fragment/consumer with its own trust and permission review. Agent-Environment must not combine both effects in one callback or grant the observer the message payload.

Before apply, produce a per-provider preview containing the resolved config path, exact fragment diff, pre-change backup/receipt, command resolution, and trust prerequisites. On removal, compare the current fragment to the owned receipt and preserve unrelated edits; if drift prevents a safe surgical removal, report conflict and leave settings untouched. Rollback restores only a verified backup after drift review. Activation requires all three provider previews and a successful persistent Notification Center acceptance for each provider; this contract does not authorize activation.

## Ownership and qualification

- Agent Continuity owns session identity, exact provenance resolution, event normalization, and provider hook shims.
- Notifications owns LLMD-63 presentation, persistence, deduplication, retry, and targeted clearing.
- Agent #3 owns LLMD-65 queued-message selection/claims/injection semantics and its dispatcher integration.
- `local_agent_bridge` owns managed provider configuration, installation receipts, trust guidance, and reversible setup.
- LLMD-64 consumers are passive and receive only allow-listed observations.

Qualify observer routing with synthetic events and a guarded sink; qualify message claims separately with disposable queue state and a fake provider injector. Verify exact-recipient switch rejection, concurrent exclusive claims, safe release before injection, uncertain-after-injection handling, payload size/time bounds, and preservation of unrelated provider settings. Never use live provider sessions for these checks unless separately authorized.
