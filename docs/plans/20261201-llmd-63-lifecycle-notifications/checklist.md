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
- [ ] Run complete notifications and Agent Continuity suites. Notifications excluding the `pyotp`-dependent file passed (235 passed, 1 skipped); full notifications collection lacks `pyotp`. Agent Continuity reported 641 passed, 1 skipped, 15 runner/process failures; child stdout capture has a focused reproduction.
- [x] Validate Task Scheduler get/register/remove JSON schema and ownership mappings against fake in-process records; no PowerShell or live scheduler calls were made.
- [x] Review task-only diff and publish a clearly labeled unqualified feature-branch checkpoint.
- [ ] Interactive Windows acceptance: install authorized shortcut/helper/outbox/broker components; verify one persistent Notification Center item per provider and targeted clear after resume.
- [ ] WSL2 forwarding acceptance, if later authorized and available.

## Current gates

- The Toolkit candidate's windowless boundary was used for focused serial and broad suite runs; it is not qualified for all child-process behavior because child stdout capture failed in an isolated existing test.
- Broad qualification is incomplete: one notifications test module cannot collect without `pyotp` in the approved interpreter, and the full Agent Continuity suite has 15 failures including reproduced runner-dependent failures.
- The host and existing task XML definitions were inspected, but Task Scheduler registration/runtime status remains unknown.
- No installation, token creation in production, provider-hook activation, external notification delivery, or Toolkit write has occurred.
