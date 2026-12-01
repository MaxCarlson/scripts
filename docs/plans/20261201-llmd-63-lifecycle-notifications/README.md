# LLMD Lifecycle Notifications Implementation Plan

> **For agentic workers:** Use the repository's established module tests and keep all simulated provider inputs and notification sinks offline.

**Goal:** Deliver durable per-agent Windows Notification Center entries for LLMD managed Codex, Antigravity, and Claude Code sessions, including reversible hook configuration previews.

**Architecture:** Extend the existing notifications package's Windows delivery and helper with stable toast identity, grouping, targeted replacement/removal, sound/banner controls, and a user-scoped LLMD app identity preview/install/remove path. Extend agent_continuity's bounded fail-open lifecycle pipeline and provider installer to normalize each provider's native completion, permission, error, resume, and exit signals into privacy-safe notification state; retain existing hook settings and emit no provider control output.

**Files / boundaries:** `modules/notifications/notifications/delivery/windows.py`, `notifications/models.py`, `notifications/windows_helper/helper.ps1`, associated notification tests/docs; `modules/agent_continuity/agent_continuity/{hooks.py,shim.py,installer.py,providers/*}.py`, provider fixtures/tests, module docs. `local_agent_bridge` is read-only and retains configuration ownership; only inspect its install-resource interfaces. Do not change registry schemas, activate live hooks, send external notifications, or invoke models.

### Task 1: Windows notification identity and management

- Add optional backward-compatible identity/group/tag, timestamp, suppress-banner, and sound settings to the delivery request path without changing the existing event registry schema.
- Render a recognizable LLMD identity and stable group/tag; replace an existing agent entry on updates and remove only the matching awaiting-input entry when work resumes.
- Add a dry-run-first, reversible per-user AppUserModelID shortcut operation and removal preview. Keep presentation payload bounded and transcript-free.
- Qualify with guarded helper/service fakes, targeted replacement/removal, malformed requests, and helper-unavailable paths.

### Task 2: Provider lifecycle adapters and reversible configuration

- Use the installed Codex `Stop`/`PermissionRequest`/`SessionEnd`, Antigravity `Stop`/`PreInvocation`/`SessionStart`, and Claude Code `Stop`/`Notification`/`PermissionRequest`/`SessionEnd` native contracts as supported by current installed versions.
- Preserve current provider hook entries and settings. Add Claude Code install/status/remove preview and exact-session/environment-to-slot resolution without modifying local_agent_bridge.
- Suppress completion until native hooks identify an actual terminal response with no continuation/background work; clear stale attention state on turn resume. Normalize only metadata and bounded status labels.
- Simulate repeated and duplicate events, concurrent slots, session switching, approval/failure/exit, malformed payloads, and delivery failure for all three providers. Never invoke a model/provider as a test.

### Task 3: Integration, documentation, and publication

- Run focused notification and agent_continuity test suites plus Ruff and diff checks; repair failures and verify task-only diff.
- Document manual activation and interactive Notification Center acceptance gates, including WSL2 forwarding feasibility and Windows retention policy limits.
- Stage only task files, commit, and push the feature branch. Do not merge to main or activate production hooks/helper.
