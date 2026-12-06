# LLMD-66 Status — 2026-12-06

- **Agent:** `#7 — provider-switching`
- **Branch:** `feature/llmd-provider-switching-20261206`
- **Base `main`:** `7959e8b8ea824b909a6b10c7ddd5f41e10c3ea23`
- **State:** Implemented and offline-qualified (guarded fixtures + real `RuntimeDiscovery` `PsutilProcessEnumerator` inventory fixtures via Toolkit `test-consumer`). No live provider launches, no production registry mutation, no installation/deployment, no Toolkit writes, and no `main` merge.
- **Installed CLI versions & capability-help provenance (read-only `--version` / `--help`):**
  - `codex-cli 0.174.0`: `--sandbox {read-only, workspace-write, danger-full-access}`, `--ask-for-approval {on-request, never}`, `--approve-for-me`, `-c model_reasoning_effort=` (`VERIFIED_REASONING_EFFORT_DOMAINS["codex"] = {low, medium, high, xhigh}`).
  - `agy 1.5.25`: `--effort {low, medium, high, xhigh, max}`, `--add-dir`, boolean `--sandbox` (not equated to Codex filesystem sandboxing).
  - `claude 2.1.337 (Claude Code)`: `--effort {low, medium, high, xhigh, max}`, `--add-dir`, `--permission-mode {acceptEdits, auto, bypassPermissions, manual, dontAsk, plan}` (managed subset excludes `bypassPermissions`).
- **Lifecycle-transition consistency & observer semantics:**
  1. `_is_sufficiently_evidenced_termination` accepts `ProcessLiveness.NOT_OBSERVED` or `ProcessLiveness.EXITED` when `process_availability is EvidenceAvailability.COMPLETE` and there are no `identity_conflict`/`evidence_conflict` flags, matching real `RuntimeDiscovery` behavior (where `observe_runtime_sessions()` omits `known_process` and returns `NOT_OBSERVED` on complete empty inventories).
  2. `_guard_unproven_session_termination` uses existing durable `dispatcher.process_observed` events and live `observe_runtime_session` on `llmd switch`, `llmd switch -r`, and `llmd start -N` to prevent bypassing exit-menu restrictions after wrapper locks are released; transitions unblock as soon as complete live observation proves termination.
  3. Reconciled `_run_pane_locked` exit ordering: `_finish_terminal_launch()` records wrapper exit (`status="exited"`), `observe_runtime_session()` classifies native liveness, `record_process_observation()` persists `detached_still_running` / `wrapper_exited_liveness_unknown` / `normal_exit`, and `emit_exit_summary()` emits the matching outcome and `resume_available=False` when detached or unproven.
- **Reconciliation delta & dependency against Agent #3 (`f6d3e6f9`):**
  - Zero edits to Agent #3-owned files (`dispatcher.py`, `runtime_discovery.py`, `events.py`, `materializer.py`, `schema.py`, `workspace_ownership.py`).
  - Shared overlap in `dispatcher_cli.py` `_run_pane_locked` around `record_process_observation`: integration must preserve `terminal_launch_id=terminal_record.get("launch_id") if terminal_record else None` from `f6d3e6f9`.
  - **Smallest integration dependency for Agent #3/GUI:** If `EXITED` classification is desired on partial Windows process inventories (where `PsutilProcessEnumerator` encounters inaccessible system processes), `DispatcherService.observe_runtime_sessions` (Agent #3-owned) would need to pass `known_process` from `terminal_launches`/launched wrapper PID; LLMD-66 does not modify `dispatcher.py`.
  - Shared-daemon discovery remains deferred to D2-04 / D5.
- **Validation receipts:**
  - Toolkit `test-consumer` (`workers=4`, capped by Toolkit consumer boundary; `import_provenance.verified=true`, 7 files: `provider_switching_test.py`, `launch_context_test.py`, `dispatcher_v2_test.py`, `dispatcher_correctness_followup_test.py`, `git_launch_context_test.py`, `claude_provider_test.py`, `mixed_version_recovery_test.py`): **215 passed in 58.18s**, exit 0 (`E:\scratch\llmd-ps-r4\llmtk-20261206T140502-5edd793382c240e89b4dc6090175f6c2-5drmkzd4\evidence.json`).
  - `git diff --check` and `python -m compileall -q`: exit 0.
- **Remaining gates:**
  - Independent review and release composition (including integration with Agent #3's `fix/llmd-process-discovery-scratch-20261206` and release version bump).
  - Live provider smoke / Codex shared-daemon discovery (D2-04 / D5).
