# LLMD Rev 1.1 AGY Messaging Integration

## Goal

Produce an offline-qualified, independently reviewable AGY-first integration candidate from refreshed Scripts main. Preserve main compatibility and exact LLMD-65 ownership semantics; do not activate hooks or perform provider I/O.

## Reconciled inputs

- Refreshed `origin/main`: `7959e8b8ea824b909a6b10c7ddd5f41e10c3ea23`.
- AGY descendant: `6f0d0a39fbf8ac58475643b22293d68e29954da3`, whose ancestry includes LLMD-65 hardening `642b0f0fc423857b3968c1844ef0a4212a10131a`; merge this stream once.
- D1 runtime-diagnostic and terminal-invocation correlation corrections: `fd63c57b5b3d25ddd3e83084eff4890a5fab7690` and `09dcf385f731840bacbb11a31fbb689038970347`. Review and port only these two commits' task deltas; preserve the combined feature version at 2.7.0.
- Rev 1.1 source file digests verified: Dispatcher master plan `cff6569ce53d12302e9c44736aa728bb4f45d5e3c1e02eefd1f35e8b30114f21`; Dispatcher checklist `4918be9bc36818a980750ae8dd8a8774b6202cfc048e2a552d24b867054c2054`. Also read the supplied portfolio plan/checklist; their observed digests are recorded in STATUS because no expected digests were supplied for those files.

## Scope and invariants

1. D1-01: preserve the refreshed-main CLI, schema, mixed-version history, profile/workflow, workspace and transfer behavior. Resolve documentation claims against implementation and do not introduce another migration or adapter.
2. D1-02: preserve exact pending-launch versus terminal-invocation correlation, duplicate suppression, late/out-of-order event safety, unknown evidence, and exact session identity. Never infer a closed process from an incomplete inventory or mutate production history.
3. D1-04: use only Toolkit's approved windowless consumer validation boundary, cap workers at 0–4, do not install dependencies or waive baseline failures, and retain receipt/import provenance.
4. D2-01/02: reuse the sidecar inbox and atomic recipient claim APIs; retain immutable GUI/slot/activation/environment/provider/runtime/native-session snapshots, preview/apply revalidation, bounded content, TTL, cancellation, no retargeting, one exclusive claim, and no retry after possible acceptance. The exact `terminal_launch_id` references the existing authoritative terminal record, which owns cwd and Git workspace provenance; do not copy that metadata into a competing store. Cover backlog pagination, exact claim owner, concurrent expiry recovery/uncertain completion, late receipts, cancellation, and activation changes during transport I/O. Do not hold dispatcher mutation locks across provider I/O.
5. D2-03: use the standalone AGY `PreInvocation` adapter and exact `conversationId` plus LLMD runtime/terminal evidence. Invoke the already-atomic `queued_deliveries_for_slot` exactly once per consumer attempt; its result is already claimed and its `claim_id` is finalization identity. Never call `claim_recipient` again for that row. `injectSteps` is uncertain provider consumption, not an acknowledgment. No idle push, live hook, Agent-Environment configuration edit, or hook activation.
6. D2-06: qualify single-agent, GUI and global selection, partial recipient outcomes, unsupported providers, and harmless simulated delivery through disposable registries. Report native delivery separately.
7. LLMD-65-91/93 and C10: cover restart/uncertainty/duplication, changed recipients, expiry, crash boundaries, transport acceptance versus consumption/result, immutable workspace/session/runtime/TTL/attempt identities, and no permission widening or repeated effect. D4 goals/checkpoints and Agent-Environment-owned resources stay outside this assignment.
8. D6-01/02: keep one isolated candidate based on refreshed main, integrate reviewed commits once, reconcile metadata/docs once, run changed-path and applicable full offline qualification using the supported boundary, and publish only this feature branch. No main merge/deployment/live provider activity.

## Acceptance evidence

- All implementation and regressions have red-to-green receipts through `test-consumer`; supported static checks and diff hygiene pass.
- Applicable `agent_continuity`, `terminal_launcher`, and `scripts_help` qualification is complete or exact unchanged baseline/runner blockers are classified and recorded without repeated blocked runs.
- The disposable AGY command/hook flow resolves one exact managed session and returns at most one claimed message; no native message is sent or consumed.
- Disposable message snapshots retain the exact terminal launch reference; cwd/worktree evidence is recovered from that authoritative record, and changing the launch reference fails revalidation.
- Version metadata is consistent; candidate inputs, exact HEAD and receipt paths appear in STATUS.
