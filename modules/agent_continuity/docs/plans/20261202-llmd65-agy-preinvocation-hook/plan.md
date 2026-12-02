# LLMD-65 standalone AGY PreInvocation hook

## Goal

Expose one standalone `llmd agy-preinvocation-hook` command that maps Antigravity's exact `conversationId` to one currently active LLMD AGY recipient and delegates one message claim/injection decision to the existing LLMD-65 consumer.

## Architecture

Keep provider payload parsing and exact-current-recipient resolution in `agent_continuity.agy_messaging_hook`. Keep claim, activation revalidation, uncertainty, expiry and no-retry semantics in `consume_agy_preinvocation` and `MessageStore`. The command speaks only the Antigravity JSON stdin/stdout protocol; diagnostics stay on stderr. Agent-Environment owns hook configuration distribution.

## Approaches

- Chosen: Add a dedicated top-level `llmd` command and focused adapter module, reusing the existing CLI executable and inbox consumer. This gives Agent-Environment an exact command without adding another inbox or a new console-script installation entrypoint.
- Rejected: Add a provider-neutral hook framework or claim logic in the adapter; both duplicate existing owners and increase the injection surface.
- Rejected: Route by GUI alias, agent name or transcript path; none is a stable native-session identity and transcript content is unnecessary.

## Global constraints

- No live AGY execution, model turns, hook activation/installation, production registry mutation, dependency installation, Toolkit writes or main merge.
- Only `conversationId`, `hookEventName`, `invocationNum`, and `initialNumSteps` determine the hook action. Transcript, prompt, workspace and path metadata are never read or logged.
- Resolve exactly one active AGY slot and then require the consumer's full activation/process/terminal snapshot revalidation.
- Return an empty JSON object when there is no exact eligible recipient or queued message; report fixed redacted diagnostic codes only on stderr.
- An emitted `injectSteps` payload remains uncertain provider consumption and cannot be automatically reinjected.

## Review focus

- Multiple or stale slots with the same native conversation ID: no recipient is selected and queued messages remain untouched.
- A slot switch between resolution and claim: consumer revalidation blocks injection or releases the proven pre-injection claim.
- Concurrent `PreInvocation` events: the store returns at most one exclusive claim and one hook response may contain a message.
- Malformed, oversized or private provider input: stdout stays valid and diagnostics do not expose it.
- Expired claim: the consumer releases it before constructing output.

## Tasks

### Task 1: Bounded identity parser and exact resolver

**Files:** `agent_continuity/agy_messaging_hook.py`, `tests/agy_messaging_hook_test.py`.

**Interfaces:** `parse_preinvocation_payload(str | bytes) -> PreInvocationContext`; `resolve_agy_recipient(DispatcherService, conversation_id) -> RecipientSnapshot | None`; `consume_preinvocation(DispatcherService, conversation_id) -> AgyInjectionResult | None`.

- [x] Add regression cases for opaque exact session routing, ambiguous/stale/unmanaged identities, malformed/oversized input, expiry, duplicate invocation, privacy and concurrent invocation.
- [x] Run the selected consumer test file against the baseline (expected collection failure because the adapter does not exist).
- [x] Implement the bounded parser and exact authoritative recipient resolution.
- [x] Run the focused tests through the Toolkit windowless consumer boundary and repair failures.

### Task 2: Standalone CLI hook protocol

**Files:** `agent_continuity/dispatcher_cli.py`, `tests/agy_messaging_hook_test.py`, package/help metadata.

- [x] Add `llmd agy-preinvocation-hook` without provider launch or configuration mutation.
- [x] Emit only `{}` or the existing AGY `injectSteps` schema on stdout; keep fixed diagnostics on stderr.
- [x] Verify parser invocation, command routing and synchronized 2.7.0 metadata.

### Task 3: Agent-Environment contract and qualification record

**Files:** `docs/agy-preinvocation-message-hook-contract.md`, this plan/status.

- [x] Publish the exact command template, Antigravity configuration fragment, registry resolution contract, timeout and rollback/distribution boundary.
- [x] Run focused new and adjacent existing messaging transport tests; preserve Toolkit receipts and baseline comparison.
- [ ] Review task-only diff, commit and push this branch.
