# LLMD Notification Broker Host Plan

**Goal:** Host `notifications.create_ingest_app` on authenticated loopback with bounded worker processes and reversible, hidden Windows startup controls.

**Decision:** Use one non-elevated Task Scheduler logon task backed by a Python supervisor and a replaceable Python ASGI worker. The worker retains Uvicorn's 20,000-request cap and exits with a private restart code only when that cap ends the server loop; the supervisor waits for that process to exit, clears only its exact stale identity record, and starts a new worker with a new instance ID. Authenticated shutdown exits normally and is never restarted. The existing toast helper only renders/removes notifications on port 1238, and the outbox task is short-lived; neither can host the API at port 1236. Task Scheduler patterns already exist in this module, so a Windows service or a new service framework is unnecessary. The task and both process layers use windowless launch settings and the host never starts the outbox worker.

**Constraints:** Bind only to `127.0.0.1`; accept shared token sources only after validation and mismatch checks; keep task start/stop/install/uninstall preview-first; never kill an unverified PID or foreign listener; cap request sizes, concurrency, keepalive, log size, and shutdown time; preserve the existing `scripts-notify` and `agents` dispatcher/messaging CLI ownership.

## File responsibilities

- `notifications/broker_host.py`: production app factory, bounded ASGI host, identity/status/shutdown routes, exclusive loopback bind, process identity record, and graceful shutdown.
- `notifications/broker_service.py`: token-safe probes, exact process ownership checks, hidden start/stop, and Task Scheduler preview/install/status/uninstall with a narrow backend interface.
- `notifications/broker_cli.py`: separate `scripts-notify-broker` controls; no edits to `agents` or dispatcher CLI.
- `notifications/config.py`: shared broker token resolution for hook/helper/provider compatibility, with secure file provisioning and mismatch rejection.
- `notifications/ingest.py`: reject oversized request bodies before JSON parsing.
- `notifications/tests/test_broker_host.py`, `test_broker_service.py`, and `test_broker_pipeline.py`: host/auth/limits, ownership and installation rollback, then full loopback hook-to-journal/outbox-to-guarded-sink lifecycle.
- `modules/agent_continuity/docs/agent-lifecycle-notifications.md` and this plan status: activation order, reversible commands, task ownership, prerequisites, and acceptance checks.

## Test sequence

1. Add failing tests for loopback-only configuration, maximum payloads, authenticated owner status/shutdown, shared token agreement, occupied-port refusal, and exact task ownership/rollback.
2. Implement the host and manager to satisfy those tests. Installation preview and apply perform no token writes; apply validates any existing credential and registers only the exact managed task. The host creates or validates the shared token only when it starts. Rollback removes only the matching managed task and preserves the shared token because existing consumers may use it.
3. Add isolated hook-to-outbox, worker-restart, task-removal-race, and authenticated-shutdown-race regressions with disposable registry/config/database/token and guarded delivery. Verify request-cap exit produces a fresh OS worker identity, while managed shutdown does not restart. No Windows toast or external provider call is made. Keep actual child-process qualification behind the approved Toolkit windowless boundary.
4. Run complete notifications and Agent Continuity suites, focused lint and diff checks through the centrally qualified windowless validator; update activation/rollback documentation and publish only after qualification.

## Operational contract

- `scripts-notify-broker status` and `health` are read-only. `start`, `stop`, `install`, and `uninstall` preview by default and require `--apply` to act.
- Status is `owned/running` only when the loopback management response matches the private instance record's PID and random instance ID. A listener on the port without that match is `occupied/unowned`; it is never stopped or replaced.
- Stop requests authenticated graceful shutdown only for the verified instance; it never terminates by PID.
- The task runs at the current user's logon with least privilege, hidden/windowless Python, one instance maximum, bounded retries on process failure, and a bounded rotating log.
- Interactive Notification Center acceptance and provider hook activation remain outside this implementation gate.
