# LLMD 2.7.1 Reliability Corrective Release — Status & Evidence (2026-12-06)

- **Agent:** `#3 — llmd-feature-implementation`
- **Branch:** `fix/llmd-reliability-20261206` (branched from `main` `a4067e70257cd925e4f8290979000152ff2aba46`)
- **Version:** `2.7.1` (`pyproject.toml`, `agent_continuity/__init__.py`, `scripts_help/registry/registry.py`, `mixed_version_recovery_test.py`)
- **State:** Offline-qualified, independently reviewed under `A1`, and ready for corrective `main` integration.

## 1. Root-Cause Investigation (Agent #6 `launch_5998e1eecd5f` & Prior Incidents)

1. **Packaging / Runtime Provenance (`No module named 'agent_continuity.native_bootstrap'`):**
   - A fresh wheel build (`pip wheel`) of `agent_continuity` `2.7.0` includes all 44 files, including `agent_continuity/native_bootstrap.py`.
   - In `C:\Users\mcarls\src\scripts\.venv\Lib\site-packages`, `agent_continuity-2.7.0.dist-info` and `__editable__.agent_continuity-2.7.0.pth` had `LastWriteTime = 2026-12-06 10:02:41 AM`, whereas Agent #6's `llmd` process launched `tlaunch_e78d09617636` at `2026-12-06T15:02:14Z` (`07:02:14 AM PST`).
   - Because `llmd` is a long-running wrapper process across provider sessions, an in-place reinstall/upgrade in `.venv` while `llmd` was running invalidated the running process's deferred lazy import (`from .native_bootstrap import provider_native_bootstrap_readiness` inside `_native_allocation_qualification()`), causing `ModuleNotFoundError` at post-exit option 4 (`2026-12-06T19:35:59Z`).
2. **Reservation Ordering & Unprotected Exception Boundary:**
   - `_native_allocation_qualification(provider)` and `workflow_prep` / `reserve_claude_session_id` ran **after** `begin_launch` / `prepare_start` and **outside** `_run_pane_locked`'s exception boundary (and `_run_pane_locked` had two separate `try:` blocks where the first only caught `ContinuityError`).
   - Any `ModuleNotFoundError`, `OSError`, or unexpected `Exception` after `begin_launch` stranded `dispatcher_pending_launches` with `status='pending'` and `failure_detail=None`.
3. **CLI Switch `cwd` Parity & Diagnostics:**
   - Direct CLI `switch` (`reuse=False`) passed `cwd=args.cwd` (`None` when `-C` omitted) to `begin_launch` instead of `cwd=effective_cwd`.
   - `dispatcher._with_captured_bootstrap_id` and `_doctor_report` did not distinguish `pre_spawn_unattempted` from `spawn_attempted_uncertain`.

## 2. Reconciled Prior Incidents

- `local-delegation-clients` (`slot_76448c68fca6`, `launch_22b600227e90`, Claude): resolved `2026-12-06T15:16:18Z` via `claude_transcript_recovery` (distinct: Claude UUID transcript verification).
- `terminal-workspace-control` (`slot_b4a690dd71f7`, `launch_28ce66e60dc0`): resolved `2026-11-27T16:53:28Z` (distinct: workspace ownership / checkpointing).
- `Knowledge-Memory` (`memory-core` `slot_ce9ffa3d89ec`, `memory-qualification` `slot_214c3721ced7`): active slots; switching/liveness parity covered in `provider_switching_test.py`.
- `agent-notifications` (`slot_ce6450296447`, `launch_5998e1eecd5f`): stranded `pending` with `failure_detail=None` and zero `bootstrap_attempt_started` / `terminal_launch_recorded` events (shared root cause: lazy `native_bootstrap` import after `begin_launch` and outside protected exception boundary).

## 3. Safe Production Recovery Procedure for Agent #6 (`launch_5998e1eecd5f`)

Production registry was **not** mutated. When ready to recover `launch_5998e1eecd5f` (`slot_ce6450296447`, `agent-notifications`):

1. Inspect read-only state (verify `attempt_state == "pre_spawn_unattempted"` and source Codex session `01a2329d-d9a6-78b2-832d-f27d4525cb49` intact):
   - `llmd doctor --gui LLM-Dispatcher --agent agent-notifications --json`
   - `llmd pending --gui LLM-Dispatcher --json`
2. Independently verify the replacement AGY session ID (and confirm whether `notifications-continuation` is still active on it).
3. Dry-run explicit association against the exact pending launch:
   - `llmd attach --gui LLM-Dispatcher --agent agent-notifications --provider agy --session-id <VERIFIED_AGY_SESSION_ID> --environment env_win_xeres_b0a5 --launch-id launch_5998e1eecd5f --cwd C:\Users\mcarls\src\scripts`
4. Apply only after dry-run verification with `--apply`.

## 4. Verification Receipts

- Full `agent_continuity` suite (`llmtk test-consumer`, `workers=4`, `import_provenance.verified=true`): **740 passed in 100.97s**, exit `0` (`E:\scratch\llmd-rel\llmtk-20261206T200436-0b1112bdde6d43ee9e025b142f1b9723-iu_98tfg\evidence.json`).
- `scripts_help` suite (`llmtk test-consumer`, `workers=0`, `import_provenance.verified=true`): **72 passed, 1 skipped in 12.17s** (`pwsh_integration_test.py` skipped due to absent `W11-powershell`), exit `0` (`E:\scratch\llmd-rel\llmtk-20261206T195556-19cd63722e6c41f7afb26e978e7d30e5-padrbppr\evidence.json`).
- Real wheel + disposable venv smoke (`scripts\.venv`, `test_installed_wheel_in_disposable_venv_imports_native_bootstrap_and_runs_cli_smoke`): **1 passed in 14.45s**, exit `0`.
- Independent review (`f7e137c8-ad99-415a-ba47-23df4f4f50fa` under `A1`): resolved Finding 2 (`claude_reserved_unattempted` `_doctor_report` guidance), added `_preflight_new_launch` to `_review`, and added tests for `claude_reserved_unattempted`, pre-spawn vs post-spawn `KeyboardInterrupt`, and `start` preflight; `except ContinuityError` intentionally preserves retryable preflight contracts tested by `test_failed_bootstrap_preflight_keeps_pending_launch_retryable` and `test_agy_native_allocation_refuses_unsupported_one_time_prompt_before_allocation` while CLI entry points block pre-reservation via `_preflight_new_launch`.
- `ruff check` on all 5 changed Python files: **0 errors**, exit `0`.
- `git diff --check`: exit `0`.
