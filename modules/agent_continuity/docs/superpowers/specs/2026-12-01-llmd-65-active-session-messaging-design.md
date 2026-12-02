# LLMD-65 Active-Session Messaging Design

## Intent

Let an operator queue a message for one running managed agent, a GUI's running managed agents, or all running managed agents, without restarting the session or typing into its terminal. The durable queue must preserve exact recipient identity and state even when transport is unavailable.

## Goals

- Build on LLMD's existing dispatcher identity, slot/session locks, environment IDs, and home directory.
- Freeze immutable recipient snapshots at send time and revalidate exact identities before any delivery attempt.
- Make queueing preview-only by default and require explicit apply authorization.
- Support bounded content, deduplication, TTL, cancellation, exclusive claims, attempt history, and explicit uncertainty.
- Qualify full state transitions with simulated adapters and independently guarded protocol components.

## Non-goals

- Live provider messaging, model turns, idle-session starts, terminal keystroke automation, session restart, or native allocation.
- Changes to Agent #6's notification/shared-hook implementation.
- Agent-to-agent messages or silent retargeting after membership/session changes.

## Approaches

1. Add messages to the existing registry schema/spool. This gives one event stream but requires a dispatcher schema transition and risks older active wrappers failing against a newer schema.
2. Add an LLMD-home sidecar SQLite inbox. This keeps the current registry schema stable and permits transactional claim/deduplication state while dispatcher records remain the identity authority. **Selected** for mixed-version safety and small scope.
3. Put messages in process memory or individual provider stores. This loses durable cross-process delivery state and splits identity authority, so it is rejected.

## Design

The inbox database lives under the existing `AGENT_CONTINUITY_HOME`/dispatcher home. `messages`, `recipients`, and `delivery_attempts` use SQLite transactions and a unique optional caller-supplied idempotency key. Each recipient row snapshots GUI ID/alias, slot ID/name/number, environment ID, provider, runtime, native session ID, exact activation ID and sequence, observed provider PID/start identity, and managed terminal launch/session identity. Message text is UTF-8, capped at 16 KiB, persisted only in the private inbox database, and never copied into diagnostics or attempt records. Delivery history contains status, timestamps, owner-process evidence, and a redacted reason only.

Recipient discovery requires an active slot, no pending launch, an exact selected provider/environment/session/activation identity, an exact running LLMD terminal-launch row, and an authoritative runtime observation reporting exact match and running liveness with one exact provider process identity. Broadcast resolution is one immutable snapshot. `queued_deliveries_for_slot` takes that complete snapshot and atomically claims only matching queued rows inside the inbox transaction; `claim_recipient` likewise requires an expected complete snapshot. Both return an opaque attempt/claim ID and a bounded claim deadline. Before claim, refresh and compare registry/terminal/process identity under the dispatcher mutation lock. Revalidate again immediately before injection; a proven pre-injection mismatch releases that attempt to queued with failed-attempt history. The global mutation lock is never held across provider I/O. An association change after the final check but during provider I/O remains uncertain and is never retried automatically. The active agent already owns its provider/session runtime locks; messaging must not recursively acquire those locks. Any mismatch fails that recipient without retargeting.

Every attempt is claimed once in an immediate SQLite transaction. A claim moves the recipient from queued to delivering and records an attempt identity and owner process evidence. A confirmed transport submission becomes delivered; an explicit receiver acknowledgement becomes acknowledged; a pre-submit refusal becomes failed; timeout, unknown response, or an expired/dead-owner in-flight claim becomes uncertain. Uncertain work is never automatically retried. If a still-identical owner process later returns a conclusive receipt for the same expired claim, it may resolve only that claim's lease-expiry uncertainty; it cannot create another attempt or overwrite uncertainty with another uncertain result. Expiration and cancellation do not interrupt in-flight provider I/O. No transport may start a new model turn unless the caller separately opted into that behavior; this release exposes no such intent.

Transport adapters receive immutable message/recipient objects and return a typed outcome. The Codex component accepts only an injected existing-thread owner handle. It requires the exact returned turn ID for `turn/steer`, the returned turn object/ID for `turn/start`, and the documented successful empty result (or an exact-thread acceptance receipt) for `thread/inject_items`; malformed or missing results remain uncertain. LLMD never discovers or starts a competing server for an existing Codex session. The separate, offline-testable AGY PreInvocation consumer claims only the full current recipient identity and creates one `injectSteps` response. That response boundary does not confirm provider consumption; it is recorded as uncertain, never delivered/acknowledged, and never retried automatically. Agent-Environment continues to own managed-hook distribution and receipts; Agent #6's shared hook files are unchanged. An idle AGY session does not receive the message before its next invocation. Claude delivery requires Channels already enabled and authenticated on the exact session. In the absence of exact owner evidence, native delivery is unavailable. OpenCode remains a protocol reference, not an LLMD provider.

## Constraints

- Keep dispatcher registry schema version 4 unchanged.
- Keep native allocation and live messaging disabled.
- Preserve legacy `llmd`/`llm-dispatcher` CLI compatibility and existing prompt flags.
- Never log or show message bodies in previews, JSON diagnostics, errors, or attempt records.
- Never infer successful delivery from queueing, ownership, process selection, or transport invocation alone.
- Keep Agent #6 hook paths unchanged and define a versioned integration contract for that owner.

## Validation

Use temporary isolated homes and guarded fake transports. Cover idempotency, concurrent broadcast, exact identity, stale identities, duplicate claimers, cancellation, expiration, partial fan-out, crash/uncertain recovery, and message redaction. Test the CLI with inline/file/clipboard sources, JSON, preview purity, `--apply`, and unsupported native gates. The current CLI persists queued messages but does not invoke a native provider transport. Separate guarded protocol conformance from any future live-provider approval.

## Native protocol references

- [Codex App Server](https://developers.openai.com/codex/app-server/): `thread/inject_items` appends raw Responses API items to a loaded thread without starting a turn; `turn/steer` requires the exact `expectedTurnId`; `turn/start` begins generation.
- [Antigravity hooks](https://antigravity.google/docs/hooks): `PreInvocation` receives `injectSteps`; injected `userMessage` is retained in the conversation. This runs only at the invocation boundary and is not an idle-session push API.
- [Claude Code Channels](https://code.claude.com/docs/en/channels): research-preview MCP channels require provider authentication and organization enablement where applicable; channels must be enabled in the running session.
- [OpenCode API](https://opencode.ai/docs/api): reviewed as a protocol reference only; OpenCode is not an LLMD-managed provider.

## Follow-on integration contracts

- **Agent #6 hook owner:** revalidate the full immutable recipient snapshot against the hook's current `conversationId` and authoritative LLMD association, then call `MessageStore.queued_deliveries_for_slot` once. That method atomically claims and returns at most the requested exact slot items with opaque `claim_id` and expiry; the returned rows are already claimed. Do not follow it with `claim_recipient` for the same item. Use `claim_id` to finalize the attempt and revalidate immediately before provider-bound injection. Release only a claim proven not injected. Use `build_agy_preinvocation_payload` only for a supported `PreInvocation` event; returning `injectSteps` remains unconfirmed provider consumption. Do not add hook files or acknowledge delivery before the injection response is emitted; crashes or ambiguous emission remain uncertain and are never automatically requeued.
- **Agent-Environment / AE-80:** expose existing-session transport capability separately from turn-start capability. Every request and receipt must bind GUI, slot, environment/runtime, provider, native session, and provider process identity; indicate whether content was accepted/persisted, whether a model turn began, and whether an explicit provider acknowledgement exists. No implicit turn, session restart, stdin/terminal input, or fallback after uncertain delivery.
- **Agent-Relay:** may later route operator messages to selected managed-session inboxes using the same frozen recipient snapshot. This foundation does not enable agent-to-agent messages or automatic relay between recipients.

## Implementation decisions left to the builder

- Use the existing local clipboard helper if one is available; otherwise fail clearly without changing the desktop or console focus.
- Use typed transport outcomes and an injected adapter registry; keep unavailable providers explicit in previews.
- Preserve exact broadcast recipient ordering by stable GUI/slot/session identity.
