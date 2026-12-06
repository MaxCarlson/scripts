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

> **CRITICAL BOUNDARY:** Agent #8 (`notifications-continuation`, session `8202945c-eb2f-4114-b60f-4bafc8f8a4df`) is a separate managed slot and **must NEVER be reassociated with Agent #6 (`agent-notifications`) as a shortcut**.

1. Inspect read-only state (verify `attempt_state == "pre_spawn_unattempted"` and source Codex session `01a2329d-d9a6-78b2-832d-f27d4525cb49` intact):
   - `llmd doctor -g LLM-Dispatcher --agent-name agent-notifications --json`
   - `llmd pending -g LLM-Dispatcher --json`
2. **Option A — Cancel proven unattempted reservation (recommended if keeping Agent #6 on Codex `01a2329d-...`):**
   - Preview: `llmd recover -g LLM-Dispatcher --agent-name agent-notifications --launch-id launch_5998e1eecd5f --cancel-unattempted --json`
   - Apply after verification: `llmd recover -g LLM-Dispatcher --agent-name agent-notifications --launch-id launch_5998e1eecd5f --cancel-unattempted --apply --json`
3. **Option B — Associate an independently verified AGY session belonging to Agent #6 (if Agent #6 separately owns an AGY session):**
   - Dry-run preview (`-d` required):
     `llmd attach -g LLM-Dispatcher --agent-name agent-notifications -p agy -i <VERIFIED_AGENT6_AGY_SESSION_ID> -e env_win_xeres_b0a5 -L launch_5998e1eecd5f -C C:\Users\mcarls\src\scripts -d`
   - Apply only after dry-run verification (`-a`):
     `llmd attach -g LLM-Dispatcher --agent-name agent-notifications -p agy -i <VERIFIED_AGENT6_AGY_SESSION_ID> -e env_win_xeres_b0a5 -L launch_5998e1eecd5f -C C:\Users\mcarls\src\scripts -a`

## 4. Upgrade Protocol (Preventing Mixed-Version Long-Running Wrappers)

Eager imports (`native_bootstrap`, `runtime_discovery`, `workspace_ownership` in `dispatcher_cli.py`) are a **mitigation**, not complete version isolation: Python's in-memory `sys.modules` and `agent_continuity.__path__` for an already-running `llmd` wrapper process still reference the package state from when `llmd` started.

1. **Before upgrading `agent-continuity` / `scripts/.venv`:** Drain or exit active long-running `llmd` wrapper processes (or run upgrades in an isolated/versioned environment rather than mutating an active `.venv` in-place).
2. **After upgrading:** Restart any long-running `llmd` session before using post-exit switching (`[4] Switch provider`, `[5] Switch agent`, `[6] Create agent`) so the process runs a single coherent installed version.
3. **Qualification:** Verify installed wheel completeness and eager imports from a disposable environment (`pip wheel` + isolated `venv` + `llmd --version` + `llmd doctor --json`).

## 5. Verification Receipts

- Full `agent_continuity` suite (`llmtk test-consumer`, `workers=4`, `import_provenance.verified=true`): **743 passed in 109.40s**, exit `0` (`E:\scratch\llmd-rel\llmtk-20261206T201220-a69be71f6e8b4492a6ce96972fb37c4c-mtmcdoeh\evidence.json`).
- `scripts_help` suite (`llmtk test-consumer`, `workers=0`, `import_provenance.verified=true`): **72 passed, 1 skipped in 12.17s** (`pwsh_integration_test.py` skipped due to absent `W11-powershell`), exit `0` (`E:\scratch\llmd-rel\llmtk-20261206T201036-5a0a926ff3d9476c9142a1a9fd67c133-vuwwxitw\evidence.json`).
- Real wheel + disposable venv smoke (`scripts\.venv`, `test_installed_wheel_in_disposable_venv_imports_native_bootstrap_and_runs_cli_smoke`): **1 passed in 14.45s**, exit `0`.
- Independent R07–R09 review (`2932d268-61c4-4dad-8482-3cfeba8d1940`): **APPROVED** (`128 passed` in focused verification).
- `ruff check` on all changed Python files: **0 errors**, exit `0`.
- `git diff --check`: exit `0`.
