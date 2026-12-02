# LLMD-65 Active-Session Messaging Implementation Plan

> **For agentic workers:** Required sub-skill: use `superpowers:executing-plans` to implement task by task. This coordinator executes the plan in one session because local inference is prohibited.

**Goal:** Add an exact-identity, durable LLMD messaging inbox and preview-first CLI with guarded delivery adapters.

**Architecture:** Keep the existing dispatcher schema stable and store inbox state in a transactional sidecar SQLite database under the existing LLMD home. Resolve and revalidate recipient identity from the dispatcher registry under the mutation lock; active provider processes already own their exact session locks, which messaging must not recursively acquire. Use injected transports and never retry uncertain attempts.

**Tech Stack:** Python 3.12+, SQLite, argparse, existing dispatcher/runtime discovery, pytest and guarded protocol fixtures.

**Spec:** `docs/superpowers/specs/2026-12-01-llmd-65-active-session-messaging-design.md`

## Global Constraints

- No live provider messaging, model turns, production config, registry migration, native allocation, main merge, or deployment.
- Do not edit Agent #6 notification/shared-hook files.
- Leave `agent_continuity` dispatcher registry schema at version 4.
- Keep message bodies bounded to 16 KiB and out of diagnostics/logs.
- All CLI arguments have short and long forms; mutation requires `-a/--apply`.

## Review Focus

- A recipient's GUI/slot/session changes after preview: application must fail stale and never retarget.
- Runtime observation is missing, unknown, or contradictory: recipient must be excluded/fail-closed.
- Transport crashes after claim: attempt must become uncertain and never auto-retry.
- Broadcast partly succeeds: each recipient and attempt retains an independent outcome under one immutable snapshot.
- Message text appears in diagnostics, exception text, preview, or JSON: it must be redacted.

---

### Task 1: Add the LLMD-65 roadmap and status plan

**Files:**
- Modify: `docs/plans/20261123-llmd-v21/00_IMPLEMENTATION_PLAN.md`
- Create: `docs/superpowers/specs/2026-12-01-llmd-65-active-session-messaging-design.md`
- Create: this plan
- Modify: `docs/plans/20261123-llmd-v21/STATUS.md`

- [x] Confirm LLMD-63 is reserved by the existing lifecycle-notifications branch; LLMD-64/65 are not assigned in the current roadmap.
- [x] Record LLMD-64 as deferred skill-use observability and LLMD-65 as active-session messaging, with Agent #6 ownership boundary.
- [ ] Add status with verified installed versions, transport feasibility, baseline validation, and next work.

### Task 2: Durable inbox state machine

**Files:**
- Create: `agent_continuity/messaging.py`
- Test: `tests/dispatcher_messaging_store_test.py`

**Interfaces:** `MessageStore(home_dir)` provides `create_message`, `list_messages`, `cancel_message`, `claim_recipient`, `finish_attempt`, and `recover_abandoned_claims`; typed immutable `Message`, `RecipientSnapshot`, `DeliveryAttempt`, and `TransportOutcome` models make states explicit.

- [x] Write tests for bounded UTF-8 content, idempotency, TTL, cancellation, status transitions, concurrent claims, partial fan-out, crash uncertainty, and content redaction.
- [x] Run focused tests to confirm expected failures before implementation, then implement the sidecar SQLite schema and transaction methods without changing dispatcher schema v4.
- [x] Run focused tests through Toolkit `test-consumer` at `a9d587b8fba030d8c6d050eb57e82b0792adcade`. Four messaging test files passed **59 tests with four xdist workers**. Receipt: `C:\llmd57\.scratch\llmd65-xdist-validation\llmtk-20261202T001650-04e93f488c03469d90439d82c4c7dad4-8zmros51\evidence.json`.

### Task 3: Exact recipient selection and revalidation

**Files:**
- Modify: `agent_continuity/dispatcher.py` or create a focused resolver in `agent_continuity/messaging.py`
- Test: `tests/dispatcher_messaging_recipients_test.py`

**Interfaces:** `resolve_message_recipients(dispatcher, selection) -> tuple[RecipientSnapshot, ...]` selects active managed sessions only; `revalidate_message_recipient(dispatcher, snapshot) -> None` fails stale identities and liveness under slot/session locks.

- [x] Test GUI, agent, and global snapshots; inactive/paused/pending/unknown exclusion; exact runtime evidence; provider switch and stale-session refusal.
- [x] Run focused tests to confirm expected fail-closed failures.
- [x] Implement selection and mutation-locked snapshot revalidation; do not acquire runtime locks held by the active provider process.
- [x] Run focused exact-recipient and dispatcher-backed guarded delivery regressions through the qualified boundary as part of the 59-test xdist selection.

### Task 4: Guarded transport contracts

**Files:**
- Create: `agent_continuity/messaging_transports.py` (or a small focused module)
- Test: `tests/dispatcher_messaging_transport_test.py`

- [x] Test adapter acceptance/refusal/uncertain outcomes, no retries, explicit acknowledgement, and idle-turn intent gating with fake adapters.
- [x] Implement the injected transport protocol and guarded adapter; add Codex request payload construction for an already-injected exact thread owner, without launching a server.
- [x] Record Codex/AGY/Claude capability gates and Agent #6 hook interface requirements; do not edit shared hooks.
- [x] Verify simulated transport tests and provider-specific input restrictions through the qualified boundary; native adapters remain unqualified for live use.

### Task 5: CLI and help integration

**Files:**
- Modify: `agent_continuity/dispatcher_cli.py`
- Modify: `modules/scripts_help/scripts_help/registry/registry.py` if LLMD's registered help needs updated synopsis
- Test: `tests/dispatcher_messaging_cli_test.py`

- [x] Test `llmd send` recipient selection and exactly-one `-M`, `-F`, `-Q` body source, preview purity, explicit apply, TTL, dedupe key, and JSON redaction.
- [x] Test `llmd messages` list/show/cancel and refusal of stale or unsupported delivery without message-body leakage.
- [x] Add CLI handlers/short aliases without colliding with existing `-P`, `-Q`, or prompt flags on their separate subcommands.
- [x] Re-run CLI and scripts_help tests through the qualified boundary. The combined dispatcher CLI and messaging selection had **89 passed, 2 failed**; only the two pre-existing stream-capture cases failed. LLMD-58 normal/abnormal/interrupted continuation summaries and the guarded pane-run test passed. `scripts_help` `registry_ag_test.py` and `scripts_help_test.py` passed **59** on this worktree. Receipt: `C:\llmd57\.scratch\llmd65-scripts-help\llmtk-20261202T001932-857b4268bb4b47509ea1a251a1beb846-4rhbj7rq\evidence.json`.

### Task 6: Qualification and delivery checkpoint

**Files:**
- Modify: `docs/plans/20261123-llmd-v21/STATUS.md`
- Modify: `docs/plans/20261123-llmd-v21/checklist.md`

- [x] Run the four messaging test files with xdist at the authorized validator maximum of four workers: **59 passed**. The boundary supports at most four workers; the planned 20-worker run is not available through this interface.
- [ ] Run the full `agent_continuity` suite, scoped Ruff, and diff hygiene. The release-version and public-help assertions passed in a final focused boundary run (2 passed; receipt `C:\llmd57\.scratch\llmd65-final-focused\llmtk-20261202T002008-5cd5d9f0ac174d7f95f9253b8e9fcc84-4nqy1p3l`). The bounded CLI/messaging selection's two failures also reproduce on clean baseline `db576324b3587fa9045ed256121dc5db6dd676c9` and are reported as shared Windows child-stream capture failures; assertions are unchanged.
- [ ] Exercise disposable CLI-to-managed-recipient flow with simulated providers; classify every native provider as qualified/unavailable separately.
- [ ] Review task-only diff; commit and push only the LLMD-65 feature branch. Native provider transports remain simulation-only pending Agent #6/Agent-Environment contracts and live authorization.
