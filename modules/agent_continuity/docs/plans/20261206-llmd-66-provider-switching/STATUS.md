# LLMD-66 Status — 2026-12-06

- **Agent:** `#7 — provider-switching`
- **Branch:** `feature/llmd-provider-switching-20261206`
- **Base `main`:** `7959e8b8ea824b909a6b10c7ddd5f41e10c3ea23`
- **State:** Implemented and offline-qualified (guarded fixtures via Toolkit `test-consumer`). No live provider launches, no production registry mutation, no installation/deployment, no Toolkit writes, and no `main` merge.
- **Installed CLI versions & capability-help provenance (read-only `--version` / `--help`):**
  - `codex-cli 0.174.0`: `--sandbox {read-only, workspace-write, danger-full-access}`, `--ask-for-approval {on-request, never}`, `--approve-for-me`, `-c model_reasoning_effort=` (`VERIFIED_REASONING_EFFORT_DOMAINS["codex"] = {low, medium, high, xhigh}`).
  - `agy 1.5.25`: `--effort {low, medium, high, xhigh, max}`, `--add-dir`, boolean `--sandbox` (not equated to Codex filesystem sandboxing).
  - `claude 2.1.337 (Claude Code)`: `--effort {low, medium, high, xhigh, max}`, `--add-dir`, `--permission-mode {acceptEdits, auto, bypassPermissions, manual, dontAsk, plan}` (managed subset excludes `bypassPermissions`).
- **Consolidated authorization & uncertain-liveness safeguards:**
  1. Consolidated `_switch_after_exit` interactive authorization into `_resolve_switch_context`: translates compatible invocation args, gathers persisted material settings via `_portable_invocation`, discloses every material disposition without exposing raw `repr(argv)`, preserves compatible `-C` overrides on new-session switch, and prompts once with informed verification/scope disclosure.
  2. Classified Codex wrapper exit `0` across all 4 liveness cases:
     - Positive detachment (`ProcessLiveness.RUNNING`): `detached_still_running`, keeps active, withholds exit menu.
     - Unknown/ambiguous/unavailable (`UNKNOWN`, `AMBIGUOUS`, `None`, or non-complete/conflicted): `wrapper_exited_liveness_unknown`, blocks `[2]-[6]` in `_run_post_exit_menu`, keeps slot `active`.
     - Sufficiently evidenced termination (`ProcessLiveness.EXITED` + `EvidenceAvailability.COMPLETE` + no conflict): `normal_exit`, allows `[1]-[6]`.
- **Reconciliation delta against Agent #3 (`f6d3e6f9`):**
  - Zero edits to Agent #3-owned files (`dispatcher.py`, `runtime_discovery.py`, `events.py`, `materializer.py`, `schema.py`, `workspace_ownership.py`).
  - Only shared overlap is `dispatcher_cli.py` `_run_pane_locked` around `record_process_observation` (`f6d3e6f9` adds `terminal_launch_id=terminal_record.get("launch_id") if terminal_record else None`; integration must preserve `terminal_launch_id=...` on `record_process_observation`).
  - Shared-daemon discovery remains deferred to D2-04 / D5.
- **Validation receipts:**
  - Toolkit `test-consumer` (`workers=4`, `import_provenance.verified=true`, 7 files: `provider_switching_test.py`, `launch_context_test.py`, `dispatcher_v2_test.py`, `dispatcher_correctness_followup_test.py`, `git_launch_context_test.py`, `claude_provider_test.py`, `mixed_version_recovery_test.py`): **212 passed in 53.44s**, exit 0 (`E:\scratch\llmd-ps-r3\llmtk-20261206T135625-7bda6bfe75ea4e9fbb18d7e9fe97693e-dswv4mo7\evidence.json`).
  - `git diff --check` and `python -m compileall -q`: exit 0.
- **Remaining gates:**
  - Independent review and release composition (including integration with Agent #3's `fix/llmd-process-discovery-scratch-20261206` and release version bump).
  - Live provider smoke / Codex shared-daemon discovery (D2-04 / D5).
