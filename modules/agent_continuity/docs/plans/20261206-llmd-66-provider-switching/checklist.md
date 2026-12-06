# LLMD-66 Checklist

- [x] Verify `LLMD-66` feature-ID availability and reconcile Rev 1.4 planning context.
- [x] Unify cross-provider resolution in `launch_context.py` and `dispatcher_cli.py` across all 6 directed pairs (`codex`, `agy`, `claude`).
- [x] Translate compatible settings (`reasoning_effort`, `additional_directories`) individually and discard incompatible non-material options with diagnostics.
- [x] Keep `filesystem`, `approval`, `network`, `agy_terminal_sandbox`, and `permission_mode` distinct and fail closed without explicit authorization.
- [x] Add `-D` / `--accept-destination-defaults` (`--destination-defaults`) to `switch` and `start -N`, make interactive option 4 acceptance effective, and return safely to exit menu on cancel/recoverable incompatibility.
- [x] Ensure `-d` / `-d -j` previews never fail on material portability conflicts and pass resolved context through reservation and `_run_pane` without reconstructing discarded settings.
- [x] Add wrapper-exit `detached_still_running` safeguard and document shared-daemon detachment blocker.
- [x] Verify setting names and value domains (`VERIFIED_REASONING_EFFORT_DOMAINS`, `VERIFIED_SETTING_CONTRACTS`), informed destination-policy disclosure, `portable_context_resolved=True` directory/roundtrip invariants, `unclassified_permission` classification, and `f6d3e6f9` reconciliation delta.
- [x] Consolidate `_switch_after_exit` informed authorization across invocation and persisted settings, preserve compatible `-C` overrides, and block unsafe `[2]-[6]` menu transitions on unproven Codex termination (`UNKNOWN`/`AMBIGUOUS`/unavailable).
- [x] Align `_is_sufficiently_evidenced_termination` with real `RuntimeDiscovery` observer semantics (`NOT_OBSERVED`/`EXITED` + `COMPLETE`), prevent direct `switch`/`switch -r`/`start -N` circumvention via `_guard_unproven_session_termination`, and reconcile `_finish_terminal_launch`/`record_process_observation`/`emit_exit_summary` ordering.
- [x] Add guarded regression suite `tests/provider_switching_test.py` (including real `RuntimeDiscovery` `PsutilProcessEnumerator` fixtures) and run Toolkit `test-consumer` qualification (215 passed).
- [x] Update `README.md`, `20261123-llmd-v21` register, `HANDOFF.md`, and `STATUS.md`.
