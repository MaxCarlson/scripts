# AGY & Claude Provider Readiness Evidence (D5-02.2 / D5-02.3 / D5-02.4 / D2-05.1 / D4-04)

This document records bounded read-only CLI capability, protocol contract, and offline fixture evidence observed on `2026-12-06` for **Antigravity (`agy`)** and **Claude Code (`claude`)**. No live provider execution, inference, installation, authentication mutation, or configuration write was performed.

## 1. Evidence Tiers (`A5-AC06`)

| Provider | CLI `--help` / `--version` Observations | Verified Protocol Contracts | Offline Fixture Qualification (`llmtk test-consumer`) | Live Runtime Support |
| --- | --- | --- | --- | --- |
| **AGY** | `agy.EXE` (`1.5.25`): `acp --stdio` (`--add-dir`, `--process-per-session`, `--worker`, `--sandbox`, `--app-data-dir`, `--gemini-dir`, `--dangerously-skip-permissions`), `conversations`, `--conversation`/`-r`/`--resume`, `--continue`/`-c`, `--mode`, `--remote-control`. No top-level `goal` CLI subcommand. | **ACP `initialize` (operator-captured AGY response):** `agentCapabilities.loadSession=true`, `sessionCapabilities.resume={}`, `sessionCapabilities.additionalDirectories={}` (capability objects, not Booleans). `session/new` / `session/load` / `session/resume` JSON-RPC results do not by themselves prove store isolation, sandbox, or process ownership. **PreInvocation hook:** `injectSteps` return does not prove provider consumption (`UNCERTAIN`). **/goal:** interactive slash command; submitting `/goal` may initiate a turn. | `agy_readiness_adapter_test.py` + `agy_messaging_hook_test.py`: validates `initialize` object/bool parsing (including `{}` capability objects), fail-closed requested-vs-verified state checks, PreInvocation `UNCERTAIN` + non-target isolation + restart retention, duplicate `activate`/`replace` suppression, and operator-mediated fallback. | **PreInvocation:** offline-qualified only; live consumption & ACP persistence/isolation remain **unverified / gated under `D5-04` & `D4-04.6`**. **Immediate idle push:** unsupported. |
| **Claude Code** | `claude.exe` (`2.1.337 (Claude Code)`): `--session-id <UUID>`, `--resume <UUID>`, `--bg`/`--background`, `agents [--json] [--all] [--cwd]`, `attach`, `logs`, `stop|kill`, `rm`, `respawn`. No `--channels` or `--dangerously-load-development-channels` flag; no top-level `goal` CLI subcommand. | **Supervisor:** `claude agents --json` provides read-only inventory (supervisor `id` distinct from native `sessionId` UUID); no non-interactive `send`/`inject` command. **Channels (`notifications/claude/channel`):** one-way MCP notification with no qualified model-visible delivery receipt; caller Booleans cannot establish trust, ownership, or no-turn guarantees. **Native `/goal`:** no verified automation API. | `claude_readiness_adapter_test.py` + `claude_provider_test.py`: validates strict `claude agents --json` parsing, `ClaudeChannelTransport` staying unconditionally unsupported/queue-only (`deliver_one` leaves messages queued), and `ClaudeGoalAdapter` returning `unsupported` + operator-mediated `plain_objective_fallback`. | **Channels & native `/goal`:** **unsupported / unverified**. **CLI/supervisor baseline:** live `--bg` worker custody/accounting remains **gated under `D5-04`**. |

## 2. AGY Findings (`D5-02.2`, `D4-04.2`, `D4-04.3`)

- **PreInvocation retention:** `agy_messaging_hook.py` + `consume_agy_preinvocation` remain the only offline-qualified AGY message delivery surface. Returning `injectSteps` is not provider-consumption proof, so delivery attempts record `TransportOutcome.UNCERTAIN` (`agy_provider_consumption_unconfirmed`) before exposing payload.
- **ACP capability & effective-state verification (`agy_readiness.py`):**
  - `parse_agy_acp_capabilities` parses `agentCapabilities.loadSession` as a boolean and `sessionCapabilities.resume` / `sessionCapabilities.additionalDirectories` as ACP capability objects (`{}`) or booleans, rejecting malformed types.
  - `AgyAcpReadinessAdapter.open_session` strictly separates requested parameters (`requested_cwd`, `requested_additional_dirs`, `requested_app_data_dir`, `requested_gemini_dir`, `requested_sandbox`, `requested_process_per_session`) from independently verified effective state (`effective_cwd`, `effective_additional_dirs`, `verified_app_data_dir`, `verified_gemini_dir`, `verified_sandbox`, `verified_ownership`). Missing, mismatched, or unverified state fails closed (`ok=False`) and never reports readiness.
- **Interactive `/goal` boundary (`AgyGoalAdapter`):**
  - Keeps `slot.workflow_type`, native `/goal` state, task authorization, and independent evidence distinct.
  - Read-only queries return `unknown` unless explicitly observed.
  - `plan_goal_action` suppresses duplicate objectives for both `activate` and `replace`, accurately marks interactive `/goal` directives as turn-initiating (`starts_new_turn=True`, `operator_mediated=True`), and falls back to operator-mediated `plain_objective_fallback` (`starts_new_turn=False`) when non-interactive.

## 3. Claude Code Findings (`D5-02.3`, `D2-05.1`–`D2-05.3`, `D4-04`)

- **Supervisor vs Channels vs SDK comparison (`D2-05.1`):**
  - *Native background supervisor (`--bg`, `agents --json`, `attach`, `stop`, `rm`, `respawn`):* Useful for read-only inventory (`ClaudeSupervisorInspector`, distinguishing supervisor short `id` from native `sessionId` UUID) and interactive attach, but exposes **no** non-interactive targeted message `send`/`inject` command.
  - *Channels (`notifications/claude/channel`):* Absent from installed `claude 2.1.337 --help` (`--channels` unsupported) and lacks a qualified model-visible delivery receipt contract. Treated as **unsupported / queue-only** (`ClaudeChannelTransport` always returns `TransportCapability(False, "claude_channels_unsupported")` and `TransportOutcome.FAILED` so `deliver_one` keeps deliveries queued).
  - *Agent SDK:* Separate client-owned runtime with higher ownership/accounting/permission cost; not selected over CLI baseline + queue-only fallback.
- **Native goal boundary (`ClaudeGoalAdapter`):** Returns `native_goal_state="unsupported"` and operator-mediated `plain_objective_fallback` without initiating turns or widening permissions.

## 4. Compatibility, Rollback & Unresolved Unknowns (`D5-02.4`)

- **Complexity avoided:** No competing goal engine, no speculative Channels delivery adapter, no background daemon/supervisor rewrite, and no `--dangerously-skip-permissions` widening.
- **Rollback:** `agy_readiness.py` and `claude_readiness.py` are isolated under `agent_continuity/providers/` with zero changes to shared dispatcher/messaging/workflow contracts.
- **Unresolved unknowns (gated under `D5-04` / `D4-04.6`):** Live AGY ACP `session/load`/`session/resume` persistence, store isolation, sandbox enforcement, and `PreInvocation` hook consumption proof; live Claude `channels` availability on future builds and Windows `--bg` worker custody/accounting.
