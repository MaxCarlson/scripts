# LLMD-66 Status — 2026-12-06

- **Agent:** `#7 — provider-switching`
- **Branch:** `feature/llmd-provider-switching-20261206`
- **Base `main`:** `7959e8b8ea824b909a6b10c7ddd5f41e10c3ea23`
- **State:** Implemented and offline-qualified (guarded fixtures via Toolkit `test-consumer`). No live provider launches, no production registry mutation, no installation/deployment, no Toolkit writes, and no `main` merge.
- **Residual hardening (post-`675e47ee`):**
  1. Verified provider setting names and value domains from installed `codex`, `agy`, and `claude` CLI `--help` metadata (`VERIFIED_REASONING_EFFORT_DOMAINS`, `VERIFIED_SETTING_CONTRACTS`: Codex `{low, medium, high, xhigh}`; AGY/Claude `{low, medium, high, xhigh, max}`); unverified values are classified `unsupported` rather than forwarded.
  2. Informed destination-policy authorization in JSON previews (`destination_policy`: `authorization_scope="destination_defaults_only"`, `material_source_settings`, `requested_destination_settings`, `effective_policy_verification`) and interactive option 4 prompts; `-D` never bypasses path, instruction, runtime, or session-identity checks.
  3. Audited `portable_context_resolved=True` and persisted-context reconstruction: `_run_pane_locked` enforces `_validate_additional_directories` unconditionally, and unsupported non-material settings (`search`, unsupported `terminal_settings`) are stripped from persisted `portable_snapshot`.
  4. Classified `configuration_keys` and `unclassified_native_options` as `unclassified_permission` (`MATERIAL_PORTABILITY_KEYS`) and added `"network"` to `_requested_permission_settings`.
  5. Explicitly classified `UNKNOWN`/`AMBIGUOUS` Codex wrapper-exit liveness without altering shared recovery schemas or interfaces.
- **Reconciliation delta against Agent #3 (`f6d3e6f9`):**
  - Zero edits to Agent #3-owned files (`dispatcher.py`, `runtime_discovery.py`, `events.py`, `materializer.py`, `schema.py`, `workspace_ownership.py`).
  - Only overlap is `dispatcher_cli.py` `_run_pane_locked` around `record_process_observation` (where `f6d3e6f9` adds `terminal_launch_id=terminal_record.get("launch_id") if terminal_record else None` and `LLMD-66` adds positive-detachment `still_running_after_wrapper_exit` and `unknown_liveness_after_wrapper_exit` classification). During integration, preserve `terminal_launch_id=...` on `record_process_observation`.
  - Shared-daemon evidence limitation (for D2-04 / D5): wrapper exit `0` with `UNKNOWN`/`AMBIGUOUS` runtime liveness cannot rule out a shared Codex daemon holding the thread without `session_id` in process `argv`.
- **Validation receipts:**
  - Toolkit `test-consumer` (`workers=4`, `import_provenance.verified=true`, 7 files: `provider_switching_test.py`, `launch_context_test.py`, `dispatcher_v2_test.py`, `dispatcher_correctness_followup_test.py`, `git_launch_context_test.py`, `claude_provider_test.py`, `mixed_version_recovery_test.py`): **211 passed in 49.95s**, exit 0 (`E:\scratch\llmd-ps-r2\llmtk-20261206T134801-e1dc9e86b602414782385cf1ed0d5251-s6qoso7o\evidence.json`).
  - `git diff --check` and `python -m compileall -q`: exit 0.
- **Remaining gates:**
  - Independent review and release composition (including integration with Agent #3's `fix/llmd-process-discovery-scratch-20261206` and release version bump).
  - Live provider smoke / Codex shared-daemon detachment detection (D2-04 / D5).
