# LLMD-66 — Cross-Provider Switching, Destination-Policy Authorization, and Detachment Safeguards

- **Incident:** `LLMD-INC-20261206-01`
- **Branch:** `feature/llmd-provider-switching-20261206`
- **Base `main`:** `7959e8b8ea824b909a6b10c7ddd5f41e10c3ea23`

## Scope

1. **Coherent cross-provider launch-context resolution (`launch_context.py`, `dispatcher_cli.py`):**
   - Translate compatible settings (`reasoning_effort`, `additional_directories`) individually across all 6 directed provider pairs (`codex`, `agy`, `claude`).
   - Discard incompatible non-material options (`search`, `no_alt_screen`, `no_daemon`, `strict_config`, source `model`/profile) with diagnostics.
   - Keep material permission models distinct: Codex `filesystem`/`approval`, AGY boolean `agy_terminal_sandbox`, Claude `permission_mode`, and `network`. Never silently equate AGY boolean `--sandbox` with Codex filesystem sandboxing.
2. **Explicit destination-policy authorization & preview/execution parity:**
   - Add `-D` / `--accept-destination-defaults` (`--destination-defaults`) to `llmd switch` and `llmd start -N`.
   - Keep `-d` / `--dry-run` (and `-d -j`) non-failing while reporting `destination_policy` (`authorization_required`, `authorized`, `material_conflicts`, `discarded_non_material`) and exact candidate `argv`.
   - Make interactive exit-menu option 4 (`_switch_after_exit`) destination-defaults acceptance effective, return safely to the exit menu on cancellation or recoverable incompatibility, and pass the resolved context through preview, reservation, and `_run_pane` without reconstructing discarded settings.
3. **Codex client detachment safeguard:**
   - On wrapper exit `0`, query `dispatcher.observe_runtime_session(provider, environment_id, session_id)`. When `process_liveness` or `known_process_liveness` is `RUNNING`, record `outcome="detached_still_running"`, keep the slot `active`, and withhold terminal-exit menu actions.
   - **Documented blocker:** If a Codex client detaches into a shared daemon whose process `argv` lacks `session_id` (and without PTY/stdout capture or an authenticated `thread/read` RPC), process-argv discovery alone cannot distinguish detachment from clean exit (pending D2-04 / D5).
