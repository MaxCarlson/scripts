# Broker host and activation checklist

## Implementation

- [x] Inspect existing host/task/listener state read-only; choose existing Task Scheduler management rather than add a service framework.
- [x] Add bounded loopback broker process around `notifications.create_ingest_app`.
- [x] Add preview-first status, health, start, stop, install and uninstall controls.
- [x] Add `scripts-notify-broker` as a separate console entry point and synchronize package/module/help registry metadata.
- [x] Require authenticated instance identity before graceful shutdown; never stop an unowned port occupant.
- [x] Reuse the notification token, SQLite journal/outbox, Windows helper and existing outbox retry path.
- [x] Preserve the 20,000-request worker bound and restart only cap-exited workers under a supervisor with a fresh process/instance identity.
- [x] Recheck authenticated shutdown identity and report replacement-worker races without stopping another instance.
- [x] Recheck exact task definition at removal and cover ownership mutation between inspection and removal.
- [x] Document the shared observation envelope, passive telemetry boundary, Agent #3 message-claim requirements, and Agent-Environment managed-hook contract.
- [x] Bound request payloads, concurrency, keepalive, socket backlog, log rotation, startup and shutdown waits.
- [x] Add isolated tests for shared token compatibility, manager preview/rollback, auth/status, and hook-to-outbox recovery with a guarded helper sink.
- [x] Document provider and Windows activation/rollback prerequisites without changing Toolkit.
- [x] Run Ruff static checks on the changed Python sources and tests.
- [x] Run `git diff --check` and a whitespace scan of new files.
- [x] Verify package entry point, CLI help registry version, and test-extra dependency metadata in the qualified focused selection.
- [x] Run focused lint on changed Python sources.
- [x] Author cap-restart, worker identity, shutdown-race, and task-removal-race regressions; mark outbox-persistence/retry coverage explicitly in the pipeline test.

## Qualification and publication

- [x] Run focused broker/config/pipeline regressions through Toolkit's scoped serial windowless runner: 25 passed, imports verified; one transient startup failure passed on isolated retry and in the subsequent full focused selection.
- [x] Complete offline Notifications, Scripts Help, and impacted Agent Continuity suites: Notifications full 24-file selection (including `test_phase09_synthetic_e2e.py` via Toolkit `adba885e` `--source-package` for `remote_control`, `scheduler`, `standard_ui`) passes 241 with 1 skip; Scripts Help passes 72 with 1 skip; Agent Continuity full selection passes all 752 tests at `4fe18c2e` and impacted selection passes 230/231 at `692c1a97` (1 pre-existing `.pytest_tmp_root` failure in worktree, clean in isolated clone).
- [x] Run the complete Scripts Help test selection: 72 passed, 1 skipped because the adjacent `W11-powershell` repository is unavailable.
- [x] Validate Task Scheduler get/register/remove JSON schema and ownership mappings against fake in-process records; no PowerShell or live scheduler calls were made.
- [x] Review task-only diff and publish a clearly labeled unqualified feature-branch checkpoint.
- [ ] Interactive Windows acceptance: install authorized shortcut/helper/outbox/broker components; verify one persistent Notification Center item per provider and targeted clear after resume.
- [ ] WSL2 forwarding acceptance, if later authorized and available.

## Current gates

- The Toolkit windowless boundary passed the full 41-file Agent Continuity selection (752 passed) in a clean short-path clone with `core.longpaths=true` scoped to the run. The original worktree's ignored `.pytest_tmp_root` was preserved.
- Notifications full collection is incomplete because the approved Toolkit interpreter lacks declared `pyotp`; no dependency installation was performed.
- The host and existing task XML definitions were inspected, but Task Scheduler registration/runtime status remains unknown.
- No installation, token creation in production, provider-hook activation, external notification delivery, or Toolkit write has occurred.

## 2026-12-02 reconciliation follow-up

- [x] Reconcile the feature candidate with latest fetched `origin/main`; preserve unrelated `snips`/`.gitignore` changes.
- [x] Review Agent #3 messaging candidate `d5afb20bee22f0c828464c1e595cc13aba171e8c` for shared-path compatibility without merging it or making it a release prerequisite.
- [x] Correct Codex retry-attempt failure classification and remove/clean up its obsolete `PostModelRequest` notification hook; preserve unrelated provider hooks.
- [x] Correct Antigravity max-invocation/token-budget termination classification and document native Goal Mode evidence limits.
- [x] Independently check current Claude task, background notification, turn-failure, and session-end semantics; explicitly leave global goal completion unsupported.
- [x] Run focused provider lifecycle and reversible installer regressions through the Toolkit windowless boundary: 30 passed, imports verified; Ruff and `git diff --check` pass.
- [x] Run complete notifications suite after `pyotp>=2.9.0` is available in the approved Toolkit environment (resolved via Toolkit `adba885e` `--source-package` for `remote_control`, `scheduler`, `standard_ui` and `.venv` `pyotp==2.12.4`; `241 passed, 1 skipped`).
- [x] Re-run all 41 Agent Continuity files in the clean short-path clone with invocation-scoped `core.longpaths=true`: 752 passed, imports verified; no product or Toolkit changes were needed.
- [ ] Windows setup/Notification Center acceptance remains a separately authorized activation requirement; no package refresh, task registration, hook activation, or delivery occurred.

## 2026-12-06 release reconciliation and candidate qualification

- [x] Merge exact released `origin/main` `a4067e70257cd925e4f8290979000152ff2aba46` into the feature branch; candidate merge is `697be37e96ca080d28466f59be6d8bf6086d3958`.
- [x] Resolve version conflicts to LLMD `2.7.0`; preserve messaging, provider switching, launch correlation and validation corrections. No notification/message hook combination.
- [x] Reconcile activation guidance to the released `agent-continuity==2.7.0` package metadata; retain Notifications package metadata `1.0.0`.
- [x] Verify Toolkit-approved interpreter: Python 3.12.10, pytest 9.2.0, Toolkit revision `e86b4f59108b6808a940f3010fde0a5c8770f531`; `pyotp` absent and no installation attempted.
- [x] Run impacted continuity/lifecycle selection: 127 passed, imports verified.
- [x] Run Notifications selection excluding only the dependency-blocked synthetic E2E: 240 passed, 1 skipped, imports verified, including durable banner/sound preference regression (`llmtk-20261206T181242-4c075868830a42d9b8eed4a6ccdf49f8-xzbloifr`).
- [x] Repair the time-sensitive RC retention test fixture using relative UTC timestamps; exact test passed without changing production behavior.
- [x] Run Scripts Help suite: 72 passed, 1 skipped, imports verified against `modules/scripts_help/scripts_help`; exact invocation/receipt `llmtk-20261206T181513-91c812d671db4d1abe0e37cf9df742b2-m4jg_c4t`.
- [x] Run Ruff on the current changed Python files: standalone Ruff 0.15.12 reports `All checks passed!`; `git diff --check` passed. Ruff remains absent from the Toolkit venv; no dependency was installed.
- [x] Full Agent Continuity candidate qualification: 752 passed across 41 files in 271.15s, imports verified, using a clean clone of published commit `4fe18c2e` and short-path external scratch with `core.longpaths=true` scoped to the Toolkit run.
- [x] Notifications synthetic E2E and complete suite after Toolkit owner supplies the declared `pyotp` and cross-module dependencies in the approved interpreter (`241 passed, 1 skipped` via `adba885e`).
- [ ] Agent #3 independent LLMD-63 review and release sequencing before main merge; A1 removes routine GUI review only for releases eligible for Agent #6 independent review.
- [ ] Separately authorized Windows activation, provider-session restart, persistent Win+N acceptance for all three providers, exact-slot clearing, and rollback validation.

## 2026-12-06 persistent assignment follow-up

- [x] Reverify notification branch and `origin/main` heads using read-only HTTPS refs; both remain at the previously qualified SHAs.
- [x] Recheck approved Toolkit environment package availability without installing: `pyotp`, `remote_control`, and `scheduler` remain absent.
- [x] Independently review Agent #3's D4-01 candidate at `cf5dede651ae8dbe9ccff1abc4579dda760bd721`; record a rejection and three source-level findings in `STATUS.md`. Do not modify the D4 candidate or Agent #3-owned planning files.
- [x] Preserve prior Scripts Help receipt `llmtk-20261206T155211-b64661522a5f4b56b691a645633fa6bf-987rzs09`; rerun with corrected package root and retain exact invocation/import evidence `llmtk-20261206T181513-91c812d671db4d1abe0e37cf9df742b2-m4jg_c4t` for Agent #3.
- [ ] Run excluded synthetic E2E and complete Notifications suite only after Toolkit supplies the declared and cross-module dependencies in its approved windowless interpreter.
- [x] Complete changed-file offline static review with Ruff 0.15.12 and `git diff --check`; broader static qualification is limited to these applicable checks.
- [x] Record Agent #3's independent review of pre-fix LLMD-63 candidate `1a6f191d`: auth/token, lifecycle classification, exact activation and reversible task/hook ownership were found sound; synthetic E2E remains an explicit merge blocker.
- [x] Publish the qualification/status reconciliation at `388fe597e901ebeb59f39512e4d17a3008725198`; no implementation source or qualification evidence changed in this docs-only checkpoint.
- [x] Obtain peer review of the post-review outbox-preference fix `f7c60a34` (accepted by Agent #3 at `ac039340`); complete final LLMD-63 acceptance after full applicable qualification (`D3-02.1` / `D6-02.1`) and coordinate D3/D4 release sequencing with Agent #3; no main merge by Agent #8.
- [ ] Preserve Agent-Environment receipt-managed activation ownership and complete Windows Scheduler/Win+N interactive acceptance only after separate authorization.

## 2026-12-06 Agent #8 continuation

- [x] Record ownership transfer from Agent #6 to Agent #8 (`notifications-continuation`) on `feature/llmd-63-lifecycle-notifications`.
- [x] Reverify Toolkit approved environment (`pyotp` absent; `remote_control`/`scheduler` namespace-only; `D3-02.1` / `D6-02.1` remains blocked without dependency installation).
- [x] Independently re-review Agent #3's D4-01 candidate at `d8c5699a51da06e2c5576f06b12ac50775d38f4e`: reject pending 2 residual contract violations (invalid declared-schema `outcome`/`succeeded` returning `None` and advancing cursor; `--group-by --limit` discarding continuation info), while classifying default `query()`/CLI page accumulation as intentional compatibility behavior.
- [x] Independently review LLMD 2.7.1 reliability candidate `fix/llmd-reliability-20261206` at `9614fa77a27ff51f95a64b2f624bf70a39abdcec`: ACCEPT under `A1` (eager imports, preflight, durable bootstrap one-shot, pre-spawn exception/cancellation handling, recovery safety protecting Agent #8 AGY session from Agent #6 `launch_5998e1eecd5f`, mixed-version `2.7.1` wheel smoke, and verified `iu_98tfg`/`padrbppr` receipts).
- [x] Independently review D4-01 `2.8.0` corrections (`c6c35160`, merged at `f7f84cc4`): ACCEPT under `A1` (both residual `9331e0c0` findings resolved; verified `ra3bnc9r`/`yt9k16g9`/`zu8mdfjc` receipts).
- [x] Independently review LLMD `2.7.1` R07–R09 (`0b51517b`, merged at `5c324274`) and `fix/llmd-cancel-lock-20261206` concurrency successor: R07–R09 verified (`mtmcdoeh`/`vuwwxitw`); `cancel_unattempted_launch` `_hold_slot_lock` + `_run_pane_locked` revalidation design sound, pending commit/push and clean `test-consumer` qualification for final `2.8.1` acceptance.
- [x] Finalize `A1` acceptance for LLMD `2.8.1` (`22f9bf54` / `7e3cfc98`): verified committed `_hold_slot_lock` + `_mutation_lock` fix, `2.8.1` metadata, E17 receipts (`i9c31ph_`, `doe0qu7n`, `pmsbbdqh`), and clean-tree post-merge `sith12z6` / `uv84ay72` verification.
- [x] Reconcile `feature/llmd-63-lifecycle-notifications` against `origin/main` (`7e3cfc98`, `2.8.1`) at `34db9341` and qualify impacted suites via `llmtk test-consumer` (`scripts_help` `uv84ay72`: `72 passed, 1 skipped`; `notifications` `agtqw880`: `240 passed, 1 skipped`; `agent_continuity` impacted 8 files `sith12z6`: `181 passed`; all `working_tree_clean=True`, `import_provenance.verified=True`).
- [x] Run `test_phase09_synthetic_e2e.py` and full applicable post-reconcile qualification (`D3-02.1` / `D6-02.1`) via Toolkit `adba885e` and `.venv` `pyotp==2.12.4`.
