# Status — LLMD lifecycle notification broker host

## Current state

Implementation and deployment preparation are in progress on `feature/llmd-63-lifecycle-notifications`, based on `5c841cf13c53bd191d5afc85d2adebe88750fdd2` in `C:\Users\mcarls\.codex\worktrees\7b8a\scripts`. The original candidate changes were preserved in an explicitly unqualified checkpoint; this branch is not release-qualified.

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

1. Resolve validation without weakening the windowless boundary: provide declared `pyotp` in an approved isolated test environment and let Toolkit's owner repair/qualify child stdout capture and pane-run behavior.
2. Re-run complete notifications and Agent Continuity suites through that boundary; the focused 25-test pass remains the current candidate evidence.
3. Review the provider-event proposal with Agent #3 and Agent-Environment. Native Task Scheduler behavior remains unqualified; only fake schema records were checked. Live Scheduler registration requires separate activation authorization.
4. The feature branch checkpoint must remain labeled unqualified until these gates pass. No managed hooks, broker task, helper task, outbox task, shortcut, production token, production registry or toast delivery has been applied.
