# LLMD Rev 1.1 AGY Messaging Integration Checklist

- [x] Verify supplied Rev 1.1 Dispatcher plan/checklist digests and read all four planning inputs.
- [x] Create isolated candidate from refreshed `origin/main`; preserve the dirty main checkout and unrelated `syncmux` changes.
- [x] Merge the AGY descendant once, including LLMD-65 `642b0f0f` ancestry.
- [x] Review and port D1 runtime-UNKNOWN diagnostics and exact terminal-invocation correlation commits.
- [x] Reconcile version to the AGY feature's 2.7.0 in package, module, and help registry.
- [x] Add regressions for cross-page stale backlog, recovery/uncertain concurrency, wrong-owner completion/release/late receipt, transport-time activation drift, and one-shot AGY claim use.
- [x] Confirm a red run against the pre-fix candidate and a green focused run through Toolkit's approved consumer validator.
- [x] Run the full D1/D2 focused changed-path selection, including CLI recipient scopes and D1 diagnostic/correlation tests: 114 passed, four workers, exit 0.
- [x] Requalify the focused D1/D2 selection with the lock-during-I/O regression: 115 passed, four workers, exit 0 (193.50 seconds); the exact lock node also passed serially.
- [x] Measure exact-session AGY hook latency using disposable registries and guarded evidence only: 0.1823 sec in-process; executable startup and a live AGY hook remain unqualified.
- [x] Publish D2-06 provider eligibility, route availability, turn behavior, receipt levels and independent operational gates in `docs/messaging-capability-matrix.md`.
- [x] Run an actual subprocess CLI smoke through Toolkit's managed runner: candidate import path, version 2.7.0, redacted queue-only dry-run on a disposable home, no message-store creation. Exact-recipient/partial outcomes remain covered by guarded parser/dispatch tests, not a native provider run.
- [x] Review additional D1 gaps in final path review; no changes to legacy routes were needed.
- [x] Reconcile D1-01 baseline compatibility and D1-02 identity deltas with integrated tests for CLI/schema/history/replay, runtime evidence, mixed-version recovery and terminal-invocation correlation.
- [x] Run applicable full `agent_continuity`, `terminal_launcher`, and `scripts_help` validation through the approved boundary; classify only evidence-backed baseline or runner failures. `agent_continuity` is 692 passed/4 baseline failures; terminal launcher 79 passed; scripts_help 72 passed/1 environment-dependent skip. Exact matched baseline receipts and the two previously documented stream timeout cases are recorded in STATUS.
- [x] Record the four full-suite failures as unresolved release blockers, not a waiver. This branch is qualified for independent offline review, not for release approval.
- [x] Run scoped Ruff/static checks, version/help checks, import provenance, and diff hygiene. One test import-order issue was corrected, then Ruff and that test passed.
- [x] Update the existing LLMD v2.1 STATUS/checklist with Rev 1.1 integration evidence while retaining historical entries.
- [x] Review the task-only diff, commit and push the isolated candidate branch, and verify the remote SHA using normal Git (`99ebd0870ce31bafb8653fd46f7fde0e98808389`).
- [x] Report offline-qualified capabilities, provider gates, remaining C10 items, receipt paths, and independent AGY-first review readiness.

## Residual corrective handoff — 2026-12-02

- [x] Reproduce expiry recovery during transport return through `deliver_one()` and return only the same persisted uncertain attempt without retrying finalization or delivery.
- [x] Cover the pre-injection recovery/release race and propagate unrelated SQLite finalization errors.
- [x] Isolate the recognized-Toolkit-launcher test's import-unavailable branch; retain production resolver behavior and importable-bridge coverage.
- [x] Run the four focused regressions and all three affected test files through Toolkit's approved serial consumer boundary; **64 passed**. Exact receipts and prior full-suite limitations are in STATUS.

## Receipt-finalization atomicity correction — 2026-12-02

- [x] Keep the dispatcher mutation lock released during provider transport and continuously held from final identity revalidation through durable receipt finalization.
- [x] Verify a competing activation mutation cannot acquire the lock during paused finalization; retain the existing proof that it can acquire the lock during provider I/O.
- [x] Pass the focused lock-boundary/lifecycle regressions and the final affected-file suite (**65 passed**) through Toolkit's approved serial consumer boundary; pass scoped Ruff and diff hygiene.
