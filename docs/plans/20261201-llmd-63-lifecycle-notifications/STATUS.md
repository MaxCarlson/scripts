# Status

**Branch:** `feature/llmd-63-lifecycle-notifications`
**Base:** `origin/main` at `db576324b3587fa9045ed256121dc5db6dd676c9` (LLMD v2.5.4 release).
**State:** Reconciled, qualified, committed, and pushed at `140241ca`; main's post-exit lifecycle corrections and Procwatch changes are retained. No provider hooks or live notification infrastructure are activated.

## Implemented

- Lifecycle notices use the existing authenticated notifications journal/outbox, retry dispatcher, and Windows helper. Events use a stable per-slot identity, replace one slot entry, clear only that slot on resume, and suppress superseded delivery before retries.
- Internal session/environment/activation provenance validates current slot ownership and orders provider switches. Outbox ordering prioritizes activation sequence before timestamp, including clock-backwards cases. Provenance is excluded from toast text.
- Legacy notification consumers keep the original helper AppUserModelID and attribution. LLMD uses a dedicated `MaxCarlson.LLMD.AgentNotifications` identity and matching history-removal overload.
- Added preview-only, reversible per-user Start Menu shortcut registration/removal. Disposable Windows readback confirms the persisted AppUserModelID and identity-checked rollback; no additional permanent task is created.
- Codex, Antigravity, and Claude Code adapters have reversible hook configuration previews and provider-specific contracts. Claude `SessionEnd` clear/resume is distinguished from known exit reasons. Antigravity approval/session-end events are not fabricated; Codex Stop remains “Response finished · input state unknown.”
- Updated package metadata to agent-continuity 2.6.0 and notifications 0.3.0, plus provider/deployment/rollback documentation.

## Qualification

- Complete notifications suite passed with one skip. Qualification uses simulated provider events, disposable registries/configuration, and guarded sinks; no external notification is sent.
- Complete Agent Continuity suite passed. Its first reconciled run exposed two stale assertions (old Codex hook JSON shape and old package version expectation); the assertions now match the native `hooks` schema and candidate version 2.6.0.
- Activation-sequence/outbox ordering regression passed with a higher activation sequence and an earlier timestamp.
- Windows shortcut apply, AppUserModelID property readback, and identity-checked removal passed in an ignored disposable directory.
- Ruff checks on changed Python files and staged/unstaged `git diff --check` pass.

## Deployment blockers and acceptance gates

- Repository inspection found no production runner/task hosting `create_ingest_app` at `127.0.0.1:1236`; the lifecycle broker route is only exercised in-process by tests. Identify an existing host or add a coordinated host via its owning integration before activation. The helper and outbox retry tasks already exist; do not add another permanent service for the LLMD shortcut.
- `local_agent_bridge` owns provider configuration distribution. Toolkit integration remains read-only and must manage native hook fragments for Codex `%CODEX_HOME%\\hooks.json`, AGY `%USERPROFILE%\\.gemini\\config\\hooks.json`, and Claude `%CLAUDE_CONFIG_DIR%\\settings.json` through preview/apply/receipt/rollback. Preserve Claude permission settings and user hooks; do not deploy the archived Claude template.
- Before activation, qualify `agents.exe` resolution and registry/token access in each provider sandbox, broker/helper/outbox reachability with the user token, and provider hook trust. Verify Notification Center retention after a toast banner expires; perform interactive WSL2 forwarding qualification if that path is used.
- No production shortcut, scheduled task, provider hook, live helper/broker, or interactive toast acceptance was activated here. No main merge was performed.

## Next action

The feature branch is published at `140241ca`. Next project work is to coordinate an existing broker host or add one through its owning integration, then seek separate authorization for activation and interactive Windows/WSL2 acceptance. Do not merge to main or install hooks from this branch.
