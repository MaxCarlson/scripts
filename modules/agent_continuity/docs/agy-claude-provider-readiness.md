# AGY & Claude Provider Readiness Evidence (D5-02.2 / D5-02.3 / D5-02.4 / D2-05.1 / D4-04)

This document records bounded read-only CLI capability, version, permission, and interface evidence observed on `2026-12-06` for **Antigravity (`agy`)** and **Claude Code (`claude`)**. No live provider execution, inference, installation, authentication mutation, or configuration write was performed.

## 1. Installed Versions & Capability Matrix (`D5-02.4`)

| Provider | Installed Binary & Version | Messaging / Targeting Surface | ACP / Supervisor Surface | Native `/goal` Surface | Permission & Auth Semantics |
| --- | --- | --- | --- | --- | --- |
| **AGY** | `agy.EXE` (`1.5.25`) | **Qualified offline:** `PreInvocation` hook (`injectSteps`, terminal `UNCERTAIN` receipt in `agy_messaging_hook.py` / `consume_agy_preinvocation`). **Unsupported:** immediate idle-session push. | `agy acp --stdio` (`--add-dir`, `--process-per-session`, `--worker`, `--sandbox`, `--app-data-dir`, `--gemini-dir`, `--dangerously-skip-permissions`). Advertised capabilities (`loadSession`, `resume`, `additionalDirectories`) do not prove pre-turn persistence or existing TUI takeover. | **Interactive-only:** `/goal` is an interactive slash command & IDE/App state (`Active`, `Completed`, `Cancelled`; CLI `/tasks`). No CLI `--goal` flag or ACP goal RPC; read-only status returns `unknown`. | `--sandbox` + `--app-data-dir` / `--gemini-dir` isolate store/settings; never widen to `--dangerously-skip-permissions`. Goal mode controls stopping, not permissions. |
| **Claude Code** | `claude.exe` (`2.1.337 (Claude Code)`) | **Queue-only / Unsupported in `2.1.337`:** `claude --help` has no `--channels` or `--dangerously-load-development-channels` flag. Documented Channels require org `channelsEnabled`, `allowedChannelPlugins`, `.mcp.json`, and `--channels` opt-in, and can provoke a model turn. | **CLI / Supervisor baseline:** `--session-id <UUID>`, `--resume <UUID>`, `--bg`/`--background`, `agents [--json] [--all] [--cwd]`, `attach`, `logs`, `stop|kill`, `rm`, `respawn`. No non-interactive `send`/`inject` command. | **Unsupported:** No native `/goal` feature. `slot.workflow_type` remains metadata only; plain-objective fallback applies. | Channel events are untrusted data, never authorization. `--permission-mode`, `--restricted`, `--strict-mcp-config` preserve permission boundaries. |

## 2. AGY Findings (`D5-02.2`, `D4-04.2`, `D4-04.3`)

- **PreInvocation retention:** `agy_messaging_hook.py` + `consume_agy_preinvocation` remain the only qualified AGY message delivery surface. Returning `injectSteps` is not provider-consumption proof, so delivery attempts record `TransportOutcome.UNCERTAIN` (`agy_provider_consumption_unconfirmed`) before exposing payload.
- **ACP (`agy_readiness.py`):** `AgyAcpReadinessAdapter` qualifies `initialize` (`protocolVersion >= 1`, `agentInfo.version` prefix gate, `agentCapabilities.loadSession`, `sessionCapabilities.resume`, `sessionCapabilities.additionalDirectories`) and `session/new` / `session/load` / `session/resume` against injected fake JSON-RPC transports, enforcing exact `sessionId` match and recording `effective_cwd` / `effective_additional_dirs` without assuming idle-session push.
- **Interactive `/goal` boundary (`AgyGoalAdapter`):** Keeps `slot.workflow_type`, native `/goal` state, task authorization, and independent evidence distinct. Read-only queries return `unknown` unless explicitly observed; `plan_goal_action` suppresses duplicate objectives and falls back to `plain_objective_fallback` when non-interactive, never starting a turn, restarting a session, or widening permissions.

## 3. Claude Code Findings (`D5-02.3`, `D2-05.1`–`D2-05.3`, `D4-04`)

- **Supervisor vs Channels vs SDK comparison (`D2-05.1`):**
  - *Native background supervisor (`--bg`, `agents --json`, `attach`, `stop`, `rm`, `respawn`):* Useful for read-only inventory (`ClaudeSupervisorInspector`, distinguishing supervisor short `id` from native `sessionId` UUID) and interactive attach, but exposes **no** non-interactive targeted message `send`/`inject` command.
  - *Channels (`notifications/claude/channel`):* Absent from installed `claude 2.1.337 --help` (`--channels` unsupported). Even where documented, requires explicit session opt-in, org `channelsEnabled` / `allowedChannelPlugins`, sender allowlist/trust, and can trigger a model turn (not guaranteed no-turn append).
  - *Agent SDK:* Separate client-owned runtime with higher ownership/accounting/permission cost; not needed when CLI baseline + queue-only fallback suffices.
- **Guarded adapter (`ClaudeChannelTransport`):** Defaults to `TransportCapability(False, "claude_channels_flag_unsupported_in_installed_cli")` so `deliver_one` keeps deliveries queued. Against injected fake transports with `channels_flag_supported=True`, it enforces exact `session_id`, `channel_enabled_on_session`, `allowlist_verified`, `trust_verified`, `start_idle_turn` / `turn_free_guaranteed`, and `UNCERTAIN` on missing/ambiguous ACK.

## 4. Compatibility, Rollback & Unresolved Unknowns (`D5-02.4`)

- **Complexity avoided:** No competing goal engine, no background daemon/supervisor rewrite, no silent `--channels` or `--dangerously-skip-permissions` injection.
- **Rollback:** `agy_readiness.py` and `claude_readiness.py` are isolated under `agent_continuity/providers/` with zero changes to shared dispatcher/messaging/workflow contracts.
- **Unresolved unknowns (gated under `D5-04` / `D4-04.6`):** Live AGY ACP `session/load`/`session/resume` persistence & `PreInvocation` hook consumption proof; live Claude `channels` availability on future builds and Windows `--bg` worker custody/accounting.
