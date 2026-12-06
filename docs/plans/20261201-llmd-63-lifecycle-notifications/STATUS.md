# Status — LLMD lifecycle notification broker host

## Current state

Implementation and deployment preparation are in progress on `feature/llmd-63-lifecycle-notifications` in `C:\Users\mcarls\.codex\worktrees\7b8a\scripts`. The candidate now includes released `origin/main` `a4067e70257cd925e4f8290979000152ff2aba46` (LLMD 2.7.0), merged as `697be37e96ca080d28466f59be6d8bf6086d3958`. It preserves the released messaging, provider-switching, launch-correlation and validation changes. The notification candidate remains offline-only; production activation and GUI acceptance have not occurred.

## 2026-12-02 lifecycle correction

- Official Codex documentation confirms `PostModelRequest` runs per model-request attempt, including retries. Removed LLMD notification installation for this event and removed its failed-attempt-to-terminal-failure mapping. Install now also cleans up the obsolete managed `PostModelRequest` handler while retaining user-owned hooks. Codex has no reviewed terminal execution-failure event, so the adapter reports only supported response/approval/session lifecycle states.
- Official Antigravity docs define `MAX_INVOCATIONS` and `MAX_TOKEN_BUDGET_EXCEEDED` as stop reasons, not system errors; these now map to the uncertain response-stop label. Explicit `ERROR` remains execution failure. The native payload does not establish Goal Mode completion.
- Re-verified Claude semantics: `TaskCompleted` is task-level, `Notification.agent_completed` is a background-session-finished-or-failed notification, `StopFailure` is the API-error turn-ending event, and `SessionEnd` carries documented exit/clear/resume reasons. No global LLMD goal-completion notification is claimed for any provider.
- Reviewed Agent #3 messaging candidate `d5afb20bee22f0c828464c1e595cc13aba171e8c`: its commit changes `messaging_transports.py`, its messaging regression test, and its own plan records. It is not an ancestor of this branch and is not required by the observer notification path; no messaging files were changed.
- No `Rev 1.1 Dispatcher amendment` text was found by repository-wide search. Existing event-envelope and managed-hook ownership requirements remain documented in `modules/agent_continuity/docs/provider-event-contract.md` and `agent-lifecycle-notifications.md`.
- Approved Toolkit serial windowless run `llmtk-20261202T103646-2935ad61870a4f2e80a9b5fcda4cb6ce-ak7tf1cv`: `lifecycle_notifications_test.py` plus `installer_test.py`, **30 passed in 3.52s**, import provenance verified. Interpreter Python 3.12.10, pytest 9.2.0, Toolkit runner revision `465eb909666f5f01ee117b5d6abeb26c258cb068` (dirty). This includes the Codex retry-failure, obsolete-hook cleanup, preservation of unrelated handlers, Antigravity stop-reason boundaries, and cross-provider lifecycle checks. `ruff check --no-cache` passed on the four changed Python files; `git diff --check` passed.
- A prior boundary run of the same two files before implementation produced the expected two failing regression assertions (`llmtk-20261202T102959-e0fe987ace2a46c59a1bb2a6070d29a5-4qkbkb9d`, 2 failed / 26 passed); no unrelated failure occurred. The subsequent passing run includes all repairs.
- Read-only Toolkit ownership inspection confirms `local_agent_bridge` currently manages provider resources and the optional Claude permission contribution, but has no LLMD lifecycle hook fragment or receipt-managed install/rollback implementation. Agent-Environment must add preview/apply/receipt/rollback ownership for Codex `%CODEX_HOME%\hooks.json`, AGY `%USERPROFILE%\.gemini\config\hooks.json`, and Claude `%CLAUDE_CONFIG_DIR%\settings.json`; no Toolkit files were edited.
- Current static executable metadata confirms Codex 0.172.0 and Claude Code 2.1.334. The AGY WinGet launch executable exposes no PE version metadata; 1.5.21 remains the last recorded package metadata value and must be confirmed by the configuration owner before activation. The broker package versions are `agent-continuity==2.6.0` and `notifications==1.0.0` in source metadata.
- The approved Toolkit interpreter still lacks `pyotp`; it is declared as `notifications[dev]` (`pyotp>=2.9.0`) and present under the scripts repository venv, but that interpreter is outside the approved windowless boundary. The dependent synthetic e2e test also imports `remote_control` and `scheduler`. No dependency was installed. Full notifications suite completion therefore still needs the owner-approved test environment to include these declared test dependencies; the applicable existing 235-pass/1-skip excluding-file evidence and 25-test broker pipeline run are retained above.

The new broker host, preview-first management CLI, broker task adapter, token checks, body/concurrency/resource limits, task ownership checks, and hook-to-outbox pipeline test are present. The module package/CLI/help metadata is updated to version 1.0.0 for the new entry point. The host uses one additional current-user, limited, hidden Task Scheduler logon task because inspection found no resident host for `create_ingest_app`; existing notification storage, authentication, Windows helper and outbox worker remain in use. Installation validates an existing token and creates no token file; host startup securely provisions the token only when absent. Rollback removes only a matching task and preserves the shared token.

The broker retains Uvicorn's 20,000-request limit per worker process. A supervisor now distinguishes cap exit (private restart code) from graceful stop, waits for the prior worker to exit, removes only that worker's exact instance record if needed, and starts a new OS process with a fresh instance ID. Workers watch the exact Windows supervisor process handle and exit if their owner disappears, preventing orphan workers. Windows PID liveness uses `OpenProcess`/`WaitForSingleObject`; access denial and unknown inspection errors fail closed. Parent and worker log writes are serialized around the bounded rotating log. Shutdown requests carry the observed ID; a replacement worker rejects stale shutdowns, and the manager reports a replacement instance rather than claiming it stopped. Task removal continues to recheck the exact definition at the scheduler boundary. Regression tests cover cap exit/restart identity and spawn, shutdown polling and identity races, task mutation during removal, and persistent outbox retry after storage reopen. Package entry point, CLI help registry version, and development test dependency metadata are now checked automatically. Fake Task Scheduler response/payload tests verify get/register/remove schema mappings without invoking PowerShell or touching the live scheduler.

The shared observation envelope, passive telemetry boundary, Agent #3's queued-message claim/injection contract, and Agent-Environment managed-hook requirements are recorded in `modules/agent_continuity/docs/provider-event-contract.md`. The messaging interface remains a proposal for Agent #3 review; no competing inbox or injector was added.

## Host inspection evidence

- No existing broker listener was observed on ports 1236 or 1238 during initial read-only inspection.
- Task XML definitions for `ScriptsNotificationsToastHelper` and `ScriptsNotificationsOutboxDispatcher` were present. Task Scheduler API queries were inaccessible in the session, so their registration and current runtime state are unknown.
- `scripts-notify windows status -j` reported the helper task missing. `scripts-notify outbox task status -j` could not complete its status query because read-only storage prevented its migration attempt.
- `Get-Service` could not open the Service Control Manager; `schtasks` queries also failed. No host/task installation was applied.
- The WSL2 availability query returned `Wsl/ E_ACCESSDENIED`.

## Verification state

Windows tests were run only through the Toolkit candidate's invocation-scoped `test-consumer` boundary at `fix/urgent-validation-headless-20261201`, HEAD `465eb909666f5f01ee117b5d6abeb26c258cb068`; that Toolkit worktree is dirty and remains read-only. The focused broker/config/pipeline set first passed 22 tests (run `llmtk-20261201T225037-748d645b5ee247b5936a7d7abf9caf7f-9vlmt08m`), then passed 25 tests after metadata and scheduler schema coverage (run `llmtk-20261201T233445-2c568b5613d2405dae84b56a7201f5ce-35ty_5oq`). A later repeat had one startup test fail because the spawned broker exited before authenticated health (run `llmtk-20261201T233803-f70b8995644445bd9c88bf871e994645-hrmcze4w`); immediately rerunning only that node passed (run `llmtk-20261201T233850-dabdbaf068814e97abc20342e6c479e9-9c857q3t`), and the full focused selection then passed 25/25 (run `llmtk-20261201T233959-96593b5117874f699c7365dae8f2c219-kqegl4fm`). The transient startup cause was not reproduced and remains unknown.

The passing 25-test invocation selected `test_broker_service.py`, `test_broker_config.py`, `test_broker_host.py`, and `test_broker_pipeline.py` serially via `test-consumer --eligible-module notifications --package notifications --package-root modules/notifications --test-root modules/notifications/tests --workers 0`; `PYTHONPATH` pointed at that Toolkit checkout. Final run `llmtk-20261201T233959-96593b5117874f699c7365dae8f2c219-kqegl4fm` exited 0 with `25 passed in 11.90s`, and import provenance was verified. Runner revision was `465eb909666f5f01ee117b5d6abeb26c258cb068` (dirty); interpreter `C:\Users\mcarls\src\llm-agent-toolkit\.venv\Scripts\python.exe`, Python 3.12.10, pytest 9.2.0. A current full-suite collection cannot run because `pyotp` is missing from that approved Toolkit environment; the exact collection error was `ModuleNotFoundError: No module named 'pyotp'` in `test_phase09_synthetic_e2e.py`. It was present in `C:\Users\mcarls\src\scripts\.venv\Lib\site-packages`, which the validator rejects; no dependency was installed. The notifications `dev` extra now declares `pyotp>=2.9.0`, matching the test's direct import.

The full Agent Continuity selection (all 35 `*_test.py` files listed below, serial `--workers 0`, package `agent_continuity`, package root `modules/agent_continuity/agent_continuity`, test root `modules/agent_continuity/tests`) reported 641 passed, one skipped, and 15 failed (run `llmtk-20261201T223316-d52a53b269f94ca9be5963f72fdc7a55-x5auqycg`). It used Toolkit `test-consumer`, Python 3.12.10 / pytest 9.2.0 from `C:\Users\mcarls\src\llm-agent-toolkit\.venv\Scripts\python.exe`, Toolkit runner revision `465eb909666f5f01ee117b5d6abeb26c258cb068` (dirty). The recorded selector was all test-root-relative `--file <name>` arguments for the 35 names below. The original unique temporary-root value and shell variable expansion are not present in the retained receipt; do not treat the following reproduction recipe as the verbatim historical shell line:

```powershell
$toolkit = 'C:\Users\mcarls\src\llm-agent-toolkit\.worktree\urgent-validation-headless'
$env:PYTHONPATH = $toolkit
$python = 'C:\Users\mcarls\src\llm-agent-toolkit\.venv\Scripts\python.exe'
$temporaryRoot = '<unique external temp directory>'
$files = Get-ChildItem 'modules/agent_continuity/tests' -File -Filter '*_test.py' | Sort-Object Name
$args = @('-m','toolkit_cli.cli','test-consumer','--eligible-module','agent_continuity','--consumer-worktree','C:\Users\mcarls\.codex\worktrees\7b8a\scripts','--package','agent_continuity','--package-root','modules/agent_continuity/agent_continuity','--test-root','modules/agent_continuity/tests','--python',$python,'--workers','0','--temporary-root',$temporaryRoot,'--json')
foreach ($file in $files) { $args += @('--file',$file.Name) }
& $python @args
```

Selected test files:

```text
association_and_queries_test.py auto_association_and_discovery_test.py claude_provider_test.py cli_acceptance_test.py dispatcher_cli_test.py dispatcher_concurrency_test.py dispatcher_correctness_followup_test.py dispatcher_launch_test.py dispatcher_ops_test.py dispatcher_profiles_test.py dispatcher_schema_test.py dispatcher_service_test.py dispatcher_terminal_integration_test.py dispatcher_v2_test.py events_and_rebuild_test.py git_launch_context_test.py identifiers_test.py installer_test.py launch_context_test.py lifecycle_notifications_test.py m2_review_regression_test.py markers_and_hooks_test.py mixed_version_recovery_test.py native_bootstrap_protocol_test.py native_options_v2_test.py packaging_test.py providers_and_env_test.py review_regression_test.py runtime_discovery_test.py shims_and_adapters_test.py terminal_format_test.py terminal_launch_history_test.py workflows_and_reconciliation_test.py workspace_checkpoint_test.py workspace_e2e_qualification_test.py
```

The exact failing node IDs recorded for that run are:

```text
dispatcher_cli_test.py::test_reserved_provider_runner_streams_harmless_child_and_reports_its_pid[0]
dispatcher_cli_test.py::test_reserved_provider_runner_streams_harmless_child_and_reports_its_pid[17]
dispatcher_launch_test.py::test_cross_provider_execution_preserves_portable_context_and_destination_preferences[codex-agy]
dispatcher_launch_test.py::test_cross_provider_execution_preserves_portable_context_and_destination_preferences[agy-codex]
dispatcher_launch_test.py::test_cross_provider_execution_preserves_portable_context_and_destination_preferences[codex-claude]
dispatcher_launch_test.py::test_cross_provider_execution_preserves_portable_context_and_destination_preferences[claude-codex]
dispatcher_launch_test.py::test_cross_provider_execution_preserves_portable_context_and_destination_preferences[agy-claude]
dispatcher_launch_test.py::test_cross_provider_execution_preserves_portable_context_and_destination_preferences[claude-agy]
git_launch_context_test.py::test_git_launch_context_matches_independent_queries_for_attached_and_detached_heads
git_launch_context_test.py::test_git_launch_context_distinguishes_linked_worktree_commit_and_root
git_launch_context_test.py::test_git_launch_context_unborn_repository_reports_branch_but_no_commit
git_launch_context_test.py::test_cli_start_preview_reports_independent_commit_and_portable_context
git_launch_context_test.py::test_provider_switch_preview_drops_malformed_historical_commit_without_rewriting_event
workflows_and_reconciliation_test.py::test_local_agent_bridge_adapter_uses_only_recognized_toolkit_launcher
workspace_e2e_qualification_test.py::test_durable_ownership_transfer_cross_process_and_competing_launch_blocked
```

All 15 are confirmed failures in the suite report. Only the two dispatcher stream cases have an isolated likely runner cause: the representative `test_reserved_provider_runner_streams_harmless_child_and_reports_its_pid[0]` failed at `modules/agent_continuity/tests/dispatcher_cli_test.py:136` because `assert "guarded-stream-out" in captured.out` observed `CaptureResult(out='', err='')` (run `llmtk-20261201T224501-1a279bca430a401496acd55a0dfb7986-3yul481h`). Other cases remain cause-unconfirmed; pane-run/child-process timeouts may be runner-affected but are not attributed without evidence. GUI transferred the stdout-capture and pane-run investigation to Toolkit's owner, so no repeat Agent Continuity run was attempted and consumer tests were not weakened. An earlier complete notifications collection attempt records the `pyotp` import failure (run `llmtk-20261201T223233-d076d5d0e1914404ab7c921c6f004bdd-94ff5nwq`).

Fresh static review passed `ruff check --no-cache` for all changed Python files, `git diff --check`, and a trailing-whitespace scan. The 25-test focused run includes mocked Task Scheduler get/register/remove serialization and ownership mappings only; no actual PowerShell or scheduler operation ran. No full-suite green claim is made. The release-readiness gate remains open for an approved environment containing declared `pyotp`, Agent Continuity runner incompatibilities, native Task Scheduler qualification, and interactive acceptance. No subprocess was launched outside the candidate windowless runner during qualification.

Before receiving the replacement instruction, two direct `python -m pytest` attempts were made. The first targeted startup test exposed missing backend injection; a later temporary-process attempt exposed the short socket-bind/Uvicorn startup race, now repaired in source. Those attempts are not qualification evidence. Both temporary broker children were shut down through authenticated management requests after their private instance records were matched to their reported service, instance ID, PID and port. Their temporary files are retained; no unrelated process was stopped.

## Next actions

1. Have the Toolkit owner provide the declared `pyotp` and cross-module dependencies in the approved validation environment; rerun the excluded synthetic Notifications E2E file and then the complete suite.
2. Keep the qualified short-path, invocation-scoped Git long-path settings recorded for Windows continuity runs. No product or Toolkit runner change is required for the resolved Git temp-path failures.
3. Agent-Environment must implement the documented receipt-managed hook fragment preview/apply/rollback for Codex, AGY and Claude. Before activation, confirm AGY's installed version from authoritative package metadata and validate hook executable, registry, token and loopback access in each provider trust/sandbox context.
4. Native Task Scheduler registration/runtime and interactive Notification Center behavior remain unqualified. With separate activation authorization, follow the reversible preview sequence in `agent-lifecycle-notifications.md`, restart provider sessions after trusting updated hooks, then confirm persistent items for all three providers, exact-slot clearing on resume, and owned-component rollback.
5. Keep the candidate labeled offline-only until the missing suite and interactive acceptance gates pass. No managed hooks, broker task, helper task, outbox task, shortcut, production token, registry mutation or toast delivery has been applied.

## 2026-12-06 LLMD 2.7.0 reconciliation and qualification

- Merged `origin/main` `a4067e70257cd925e4f8290979000152ff2aba46` into this feature branch. Merge commit `697be37e96ca080d28466f59be6d8bf6086d3958` has current main as its second parent. Resolved the three package-version conflicts to `agent-continuity==2.7.0` in `pyproject.toml`, `__version__`, and its version test. Scripts Help registry metadata is 2.7.0 from main; Notifications remains 1.0.0. Accepted Agent #3 messaging changes are present from main; LLMD-63 remains an observational hook and does not combine or duplicate LLMD-65 injection.
- Approved Toolkit environment: Toolkit `e86b4f59108b6808a940f3010fde0a5c8770f531`, Python `3.12.10`, pytest `9.2.0`, serial workers `0`. Its checkout has unrelated untracked files and was not modified. `pyotp` is absent from that interpreter; it is declared by `notifications[dev]` as `pyotp>=2.9.0`. The excluded `test_phase09_synthetic_e2e.py` also imports `remote_control` and `scheduler`. No dependency was installed.
- Ruff is also absent from the approved Toolkit interpreter. Ruff checks from the prior feature candidate remain evidence for unchanged implementation sources; the current modified test fixture was imported and executed by pytest. No lint dependency was installed or run from the out-of-boundary Scripts environment.
- Impacted continuity/lifecycle files (`claude_provider_test.py`, `installer_test.py`, `lifecycle_notifications_test.py`, `m2_review_regression_test.py`, `mixed_version_recovery_test.py`): run `llmtk-20261206T155318-2be7219e7d8d4238bbc8187d6230e434-y52869hy`, 127 passed in 98.43s, imports verified.
- Notifications runnable selection: all 23 `test_*.py` files except `test_phase09_synthetic_e2e.py`. Final run `llmtk-20261206T155040-24cd7c55f8b04904bd71819b047a859f-qnhl5hgx`: 239 passed, 1 skipped in 75.20s, imports verified. The first run found a calendar-stale fixture in `test_prune_old_rc_observations`: November 1–5, 2026 timestamps exceeded the 30-day cutoff on Dec 6. Changed only test timestamps to derive from current UTC; exact node run `llmtk-20261206T155025-6633484e692142f39621a334771e8b9c-iaa_v2b3` passed. Production retention behavior was not changed.
- Scripts Help full four-file selection: run `llmtk-20261206T155211-b64661522a5f4b56b691a645633fa6bf-987rzs09`, 72 passed, 1 skipped in 24.11s, imports verified. `pwsh_integration_test.py` skipped because adjacent `W11-powershell` is absent.
- Initial full Agent Continuity selection in the original worktree with its deep sandbox temp root: run `llmtk-20261206T155536-be9df629d3df44829bd5e35e14527af7-jyl1ujlg`, 41 `*_test.py` files, 720 passed, 1 skipped, 31 failed in 959.39s, imports verified. These initial failures were subsequently resolved as test-environment path issues; exact historical node IDs are retained below.
- Exact failing node IDs from that run:
  - `dispatcher_cli_test.py::test_scratch_policy_containment_import_provenance_and_runtime_boundaries`
  - `dispatcher_launch_test.py::test_cross_provider_execution_preserves_portable_context_and_destination_preferences[codex-agy]`
  - `dispatcher_launch_test.py::test_cross_provider_execution_preserves_portable_context_and_destination_preferences[agy-codex]`
  - `dispatcher_launch_test.py::test_cross_provider_execution_preserves_portable_context_and_destination_preferences[codex-claude]`
  - `dispatcher_launch_test.py::test_cross_provider_execution_preserves_portable_context_and_destination_preferences[claude-codex]`
  - `dispatcher_launch_test.py::test_cross_provider_execution_preserves_portable_context_and_destination_preferences[agy-claude]`
  - `dispatcher_launch_test.py::test_cross_provider_execution_preserves_portable_context_and_destination_preferences[claude-agy]`
  - `git_launch_context_test.py::test_git_launch_context_matches_independent_queries_for_attached_and_detached_heads`
  - `git_launch_context_test.py::test_git_launch_context_distinguishes_linked_worktree_commit_and_root`
  - `git_launch_context_test.py::test_git_launch_context_unborn_repository_reports_branch_but_no_commit`
  - `git_launch_context_test.py::test_cli_start_preview_reports_independent_commit_and_portable_context`
  - `git_launch_context_test.py::test_provider_switch_preview_drops_malformed_historical_commit_without_rewriting_event`
  - `provider_switching_test.py::test_incident_codex_to_agy_direct_switch_preview_refusal_and_authorized_execution`
  - `provider_switching_test.py::test_incident_interactive_exit_menu_option_four_accepts_destination_defaults_and_cancels_safely`
  - `provider_switching_test.py::test_all_six_directed_provider_pairs_require_authorization_and_translate_cleanly[codex-agy-source_settings0-expected_material_keys0---effort]`
  - `provider_switching_test.py::test_all_six_directed_provider_pairs_require_authorization_and_translate_cleanly[codex-claude-source_settings1-expected_material_keys1---effort]`
  - `provider_switching_test.py::test_all_six_directed_provider_pairs_require_authorization_and_translate_cleanly[agy-codex-source_settings2-expected_material_keys2-model_reasoning_effort=high]`
  - `provider_switching_test.py::test_all_six_directed_provider_pairs_require_authorization_and_translate_cleanly[agy-claude-source_settings3-expected_material_keys3---effort]`
  - `provider_switching_test.py::test_all_six_directed_provider_pairs_require_authorization_and_translate_cleanly[claude-codex-source_settings4-expected_material_keys4-model_reasoning_effort=high]`
  - `provider_switching_test.py::test_all_six_directed_provider_pairs_require_authorization_and_translate_cleanly[claude-agy-source_settings5-expected_material_keys5---effort]`
  - `provider_switching_test.py::test_codex_client_detachment_keeps_slot_active_and_withholds_exit_menu`
  - `provider_switching_test.py::test_reused_historical_session_switch_preview_refusal_and_authorized_execution`
  - `provider_switching_test.py::test_direct_and_interactive_provider_switch_produce_identical_argv_and_context`
  - `provider_switching_test.py::test_switch_restart_recovery_preserves_pending_launch_and_blocks_duplicate_launch`
  - `provider_switching_test.py::test_informed_destination_policy_and_no_non_material_reconstruction_across_roundtrip`
  - `provider_switching_test.py::test_unclassified_config_and_unknown_options_are_material_not_harmless`
  - `provider_switching_test.py::test_codex_unknown_liveness_on_exit_zero_is_explicitly_classified`
  - `provider_switching_test.py::test_interactive_exit_menu_historical_reuse_consolidated_informed_prompt`
  - `provider_switching_test.py::test_real_runtime_discovery_complete_not_observed_allows_switch_without_lockout`
  - `provider_switching_test.py::test_real_runtime_discovery_partial_blocks_direct_switch_reuse_and_start_new_until_evidenced`
  - `provider_switching_test.py::test_real_runtime_discovery_positive_detachment_records_detached_and_blocks_switch`
- Root cause of the original failures: deep per-invocation sandbox paths caused Git for Windows to report `Filename too long` while writing temporary repository objects and `fatal: '$GIT_DIR' too big` for linked worktrees. An invocation-only `GIT_CONFIG_COUNT=1`, `GIT_CONFIG_KEY_0=core.longpaths`, `GIT_CONFIG_VALUE_0=true` resolved object paths. The original worktree also contains a pre-existing ignored `modules/agent_continuity/.pytest_tmp_root`, which triggers the scratch-policy test's assertion; it was preserved. A clean local clone at the exact published commit and short external temp root avoided both conditions.
- The eight previously failing nodes passed in the clean clone: `llmtk-20261206T164020-6adf61e3a4414ebd832deaba6936790d-n80_czvz`, 8 passed in 30.66s, imports verified. Full candidate suite then passed: `llmtk-20261206T164112-f70c177ad71246c79a68c5ebe686cc1a-r8pmnizp`, 41 files, 752 passed in 271.15s, imports verified, worker count 0. Clone was clean at `4fe18c2edf304f55799ce252c2651f9ca1dd0117`; Toolkit remains `e86b4f59108b6808a940f3010fde0a5c8770f531`, Python 3.12.10, pytest 9.2.0. All 31 historical failures are resolved under this qualified path; no continuity or provider-switching source was changed.
- The user-supplied main baseline is 723 managed continuity passes, but its receipt is not present here. The reconciled candidate has a fresh full-suite green under the approved boundary and recorded short-path environment.
- Existing Windows setup, provider fragment previews, Agent-Environment ownership requirements, restart-after-hook-change guidance, and rollback commands remain documented in `agent-lifecycle-notifications.md`. Production shortcut/task/token/broker/helper setup, hooks, external delivery, registry mutation, live provider calls, WSL2 and interactive Win+N acceptance remain unperformed and unauthorized. GUI review is still required before any main merge.

### Remaining gates

1. Toolkit owner provides `pyotp>=2.9.0` and the synthetic E2E cross-module dependencies in the approved environment; then run the excluded notification E2E file and complete Notifications suite.
2. GUI review approves release sequencing; no main merge is performed by this task.
3. Agent-Environment implements receipt-managed hook ownership for Codex, AGY and Claude. A separate activation authorization is required for package refresh, shortcut/task/broker/helper setup, trust and hook activation, external delivery, and interactive persistence/targeted-clear acceptance.
