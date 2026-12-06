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
- [ ] Complete all suites: Notifications runnable selection now passes 239 with 1 skip across 23 files; synthetic E2E remains blocked by absent `pyotp>=2.9.0`. Agent Continuity full selection reports 720 passed, 1 skipped, and 31 Git temporary-repository failures; four representative failures reproduce on current main under the same Toolkit runner.
- [x] Run the complete Scripts Help test selection: 72 passed, 1 skipped because the adjacent `W11-powershell` repository is unavailable.
- [x] Validate Task Scheduler get/register/remove JSON schema and ownership mappings against fake in-process records; no PowerShell or live scheduler calls were made.
- [x] Review task-only diff and publish a clearly labeled unqualified feature-branch checkpoint.
- [ ] Interactive Windows acceptance: install authorized shortcut/helper/outbox/broker components; verify one persistent Notification Center item per provider and targeted clear after resume.
- [ ] WSL2 forwarding acceptance, if later authorized and available.

## Current gates

- The Toolkit windowless boundary passed focused and module selections. Full Agent Continuity still has Git writes failing in disposable test repositories; four exact main/candidate paired nodes confirm an environment-boundary failure, and 27 suite failures remain unpaired.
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
- [ ] Run complete notifications suite after `pyotp>=2.9.0` is available in the approved Toolkit environment. It is declared in the package dev extra; no installation was authorized, and the synthetic end-to-end test also imports `remote_control` and `scheduler` packages.
- [ ] Re-run the 31 Agent Continuity failures after Toolkit owner resolves Git staging/initialization failures in disposable Windows test repositories; do not weaken consumer tests or alter unrelated provider/Git contracts.
- [ ] Windows setup/Notification Center acceptance remains a separately authorized activation requirement; no package refresh, task registration, hook activation, or delivery occurred.

## 2026-12-06 release reconciliation and candidate qualification

- [x] Merge exact released `origin/main` `a4067e70257cd925e4f8290979000152ff2aba46` into the feature branch; candidate merge is `697be37e96ca080d28466f59be6d8bf6086d3958`.
- [x] Resolve version conflicts to LLMD `2.7.0`; preserve messaging, provider switching, launch correlation and validation corrections. No notification/message hook combination.
- [x] Verify Toolkit-approved interpreter: Python 3.12.10, pytest 9.2.0, Toolkit revision `e86b4f59108b6808a940f3010fde0a5c8770f531`; `pyotp` absent and no installation attempted.
- [x] Run impacted continuity/lifecycle selection: 127 passed, imports verified.
- [x] Run Notifications selection excluding only the `pyotp`-dependent synthetic E2E: 239 passed, 1 skipped, imports verified.
- [x] Repair the time-sensitive RC retention test fixture using relative UTC timestamps; exact test passed without changing production behavior.
- [x] Run Scripts Help suite: 72 passed, 1 skipped, imports verified.
- [ ] Re-run Ruff on the current Python diff when available in the approved Toolkit environment; Ruff is absent there and no dependency installation is authorized.
- [ ] Full Agent Continuity candidate qualification: 720 passed, 1 skipped, 31 failed; four representative failures reproduce on main, remaining 27 are suspected but not individually baseline-matched. Await Toolkit owner investigation of test-temp Git operations.
- [ ] Notifications synthetic E2E and complete suite after Toolkit owner supplies the declared `pyotp` and cross-module dependencies in the approved interpreter.
- [ ] GUI review and release sequencing approval before main merge.
- [ ] Separately authorized Windows activation, provider-session restart, persistent Win+N acceptance for all three providers, exact-slot clearing, and rollback validation.
