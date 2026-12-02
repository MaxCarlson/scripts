# LLMD agent lifecycle notifications

LLMD lifecycle hooks publish bounded slot/status fields plus exact environment, native-session, and activation provenance to the authenticated local notifications broker. Provenance is internal ordering and current-activation evidence; it is not rendered in a toast. Provider prompts, assistant messages, transcript paths, tool arguments, and permission decisions are not accepted by the broker event model. Hooks return `{}` and fail open if LLMD or delivery is unavailable. The broker persists events in the existing SQLite journal/outbox; the existing outbox dispatcher retries helper delivery and drops superseded slot states before replay.

## Provider evidence

| Provider | Native evidence used | Status limits |
| --- | --- | --- |
| Codex 0.172.0 | `PermissionRequest`, `Stop`, `UserPromptSubmit`, `SessionEnd` | `PermissionRequest` means approval is required. `SessionEnd` is the explicit main-thread exit event. `Stop` marks a stopped response only; it is shown as “Response finished · input state unknown,” never “Awaiting input.” `stop_hook_active` suppresses hook-driven continuation notices. `PostModelRequest` runs for each model request attempt, including retries, so a failed attempt is not reported as terminal execution failure. The hook contract has no terminal execution-failure or Goal Mode/background-task signal. |
| Antigravity 1.5.21 | `SessionStart`, `PreInvocation`, failed `PostToolUse`, `Stop` | `Stop` is used only with documented `fullyIdle=true` and `continuationActive=false`. Explicit system-error termination is labeled execution failure; max-invocation/token limits are labeled as a response stop, not an execution failure. `fullyIdle` confirms no background commands/asynchronous tasks remain, but does not establish that a user prompt is awaited. Goal Mode exposes no completion field in the reviewed hook payload, so this notice is not proof that the LLMD goal is complete. Native hooks do not document approval or session-end events. |
| Claude Code 2.1.334 | `PermissionRequest`, `Notification` (`permission_prompt`, `idle_prompt`, `agent_needs_input`), `StopFailure`, `Stop`, `SessionEnd`, `UserPromptSubmit` | `PermissionRequest` and `permission_prompt` are approval signals. `idle_prompt`/`agent_needs_input` are explicit operator-input signals (the former is delayed and suppressed while background agents run). `Stop` is suppressed during hook continuation or listed background tasks/crons. `SessionEnd` reasons `clear`/`resume` clear stale waiting state; `logout`, `prompt_input_exit`, and `other` are session exit; unknown reasons are ignored. |

Current activation is checked against the latest LLMD registry row when the broker accepts an event. The notification journal orders same-slot states by activation sequence and timestamp; the outbox worker suppresses superseded items. The dispatcher records terminal-launch process exits, but this notification branch does not consume them. That is a complementary source for some managed launches, not complete evidence for attached sessions, so Antigravity session-exit notifications remain unsupported until the dispatcher owner defines a reliable interface. No approval or exit event is fabricated for Antigravity.

The reusable event envelope, observational-consumer boundary, LLMD-65 exclusive-claim and uncertain-injection contract, and Agent-Environment managed-hook requirements are documented in [provider-event-contract.md](provider-event-contract.md). The messaging method details remain subject to Agent #3's review; this module adds no inbox or message injector.

Provider contracts were checked against the official [Codex hooks](https://developers.openai.com/codex/hooks), [Antigravity hooks](https://antigravity.google/docs/hooks), [Antigravity Goal Mode](https://antigravity.google/docs/commands/goal), and [Claude Code hooks](https://code.claude.com/docs/en/hooks) documentation on 2026-12-02. Codex documents `PostModelRequest` per request attempt, including retry attempts; the adapter therefore does not translate its `failed` status into terminal agent failure. Claude `TaskCompleted` is task-level and `Notification` type `agent_completed` describes a background session finishing or failing; neither establishes completion of an LLMD agent's overall goal. Antigravity Goal Mode intercepts attempted stops, but its hook input does not identify that goal state. None of these providers' reviewed hook contracts supplies a reliable global-goal-completed signal, so notifications do not claim goal completion. Installed versions were read from package/CLI metadata without invoking a provider turn. Hook configuration previews use current native formats and preserve unrelated entries; they do not activate hooks unless `--apply` is supplied.

## Release package and running-session requirements

The source candidate versions are `agent-continuity==2.6.0` and `notifications==1.0.0` (repository package metadata). The managed environment must refresh both packages and expose the `agents`, `scripts-notify`, and `scripts-notify-broker` entry points. The broker runtime must use Python 3.11 or newer and the refreshed environment's FastAPI, Uvicorn, `notifications`, and `agent_continuity` packages; the user-session helper/outbox dependencies remain those of the existing notifications setup. Codex 0.172.0 and Claude Code 2.1.334 were confirmed from installed metadata without invoking either provider. Antigravity 1.5.21 is the last recorded package metadata version; the current WinGet shim does not expose PE version fields, so its exact installed version must be checked in the interactive owner environment before activation.

The provider hook references do not establish that each already-running Codex or Antigravity session reloads hook changes. Claude has a `ConfigChange` event for settings changes, but this is not proof that a newly added hook handler has been loaded and trusted in every open session. For a deterministic first activation, close and reopen each provider after the managed fragments are applied and trusted; do not assume existing sessions picked them up. On rollback, remove only LLMD-managed entries through the Toolkit receipt path and restart providers before checking the rollback.

## Preview and remove

Run each command with a disposable configuration directory to inspect the exact proposed JSON. The default is preview-only; `-a/--apply` writes a backup and applies it. `hooks uninstall` also previews unless `-a` is supplied.

```powershell
agents hooks install -p codex -c <disposable-codex-config> -j
agents hooks install -p agy -c <disposable-agy-config> -j
agents hooks install -p claude -c <disposable-claude-config> -j
agents hooks uninstall -p codex -c <disposable-codex-config> -j
agents hooks uninstall -p agy -c <disposable-agy-config> -j
agents hooks uninstall -p claude -c <disposable-claude-config> -j
```

Actual activation requires a separate authorization and coordination with `local_agent_bridge`, which owns provider configuration distribution. Windows desktop acceptance also requires a correctly registered Start Menu shortcut for the helper's AppUserModelID, an interactive user session, a running authenticated helper and broker, and checking that a test toast remains in Notification Center after its banner expires. Windows retention and user notification settings govern how long entries remain. WSL2 forwarding is not qualified by the offline tests; it needs an authorized interactive acceptance pass.

## Windows setup preview and activation sequence

The helper remains the non-elevated `ScriptsNotificationsToastHelper` logon task (loopback port 1238), and the retry worker remains `ScriptsNotificationsOutboxDispatcher`. The new `ScriptsNotificationsBrokerHost` task is the only new resident process: repository inspection found no production runner for `create_ingest_app` on port 1236. It runs the existing FastAPI app in one hidden, non-elevated, current-user logon process via `pythonw.exe`; it does not run delivery itself. The existing SQLite journal/outbox and retry worker remain the delivery path. The broker accepts only `127.0.0.1`; the hook and helper resolve one shared token from `%USERPROFILE%\.scripts\notifications\secrets\broker-token` unless `NOTIFICATIONS_TOKEN_FILE` overrides it. `NOTIFICATIONS_TOKEN` and `NOTIFICATIONS_INGEST_TOKEN` are validated as aliases and mismatches fail closed. Secrets are never embedded in hook JSON.

Preview the reversible setup before requesting activation:

```powershell
scripts-notify windows app-identity -j
scripts-notify windows install -j
scripts-notify outbox task install -j
```

The app-identity command's `-a/--apply` creates a per-user Start Menu shortcut with AUMID `MaxCarlson.LLMD.AgentNotifications`; `-r/--remove` previews removal and `-r -a` removes only the dedicated shortcut whose target, arguments, and AUMID match. Microsoft requires the matching Start Menu shortcut for desktop toast delivery ([AUMID registration](https://learn.microsoft.com/en-us/windows/win32/shell/enable-desktop-toast-with-appusermodelid)). Applying `windows install` or `outbox task install` is separately gated and must not be bundled with hook installation.

The broker host's setup and health controls are separate from `scripts-notify` and `agents`:

```powershell
scripts-notify-broker status -j
scripts-notify-broker health -j
scripts-notify-broker install -j       # preview only
scripts-notify-broker start -j         # preview only
scripts-notify-broker stop -j          # preview only
scripts-notify-broker uninstall -j     # preview only
```

The four mutations require `-a/--apply`. `install --apply` registers only the exact task definition owned by this module and validates an existing token without creating one. `start --apply` launches the loopback host without a visible console and creates the shared token securely only if absent. The host is authenticated by that token, limits request size/concurrency and log growth, and uses graceful authenticated shutdown. `stop --apply` refuses to stop an unowned or unverifiable listener and never kills a PID. `uninstall --apply` removes only the matching task definition; it deliberately preserves the shared token because the pre-existing helper or other notification consumers may use it.

The three existing task definitions were found on this machine as XML files, but Task Scheduler API queries were inaccessible in the inspection session. Their registration, runtime state, executable resolution and current token agreement remain unconfirmed. Before activation, check them in the interactive user context with `scripts-notify windows status -j`, `scripts-notify outbox task status -j`, and Task Scheduler UI; do not infer an installed/running state from the XML files alone. The new broker task is not registered unless separately installed.

`local_agent_bridge` owns config distribution. Toolkit's current setup manages Codex/AGY resources and Claude resources only when `-c claude` is explicit; its Claude permission contribution is opt-in and shares `<claude-dir>/settings.json`. It explicitly forbids deploying the archived `dotfiles_llms/claude/settings.json`. Required Toolkit integration is to own managed hook fragments for all three providers through its preview/apply/receipt/rollback path:

| Provider | Managed file | Hook adapter | Required activation check |
| --- | --- | --- | --- |
| Codex | `%CODEX_HOME%\hooks.json` (default `%USERPROFILE%\.codex\hooks.json`) | `agents hook-notify -p codex` | Review hook trust in Codex's `/hooks` UI; verify its command sandbox can read the LLMD registry/token and call loopback. |
| Antigravity | `%USERPROFILE%\.gemini\config\hooks.json` | `agents hook-notify -p agy` | Review hook trust in AGY's `/hooks` UI; verify its command sandbox can read the LLMD registry/token and call loopback. |
| Claude Code | `%CLAUDE_CONFIG_DIR%\settings.json` (default `%USERPROFILE%\.claude\settings.json`) | `agents hook-notify -p claude` | Review user-scope hook trust; merge with existing permission settings and user entries. |

Agent Continuity provides each adapter command and managed marker; Toolkit must not copy hook text into its archived Claude template. None of these provider files has been changed by this host task.

Before Toolkit implementation, verify that its managed commands resolve `agents.exe` or the intended Python entry point for every provider process, and that the provider hook sandbox can read the selected LLMD registry and notification token paths. The current interactive PATH resolves `agents.cmd` to `C:\Users\mcarls\src\scripts\bin\agents.cmd`, but that is not proof that the candidate command has been installed or is visible inside any provider sandbox. Hook payloads contain only the bounded lifecycle fields and exact native-session provenance. The broker token is read at runtime from `%USERPROFILE%\.scripts\notifications\secrets\broker-token` (or `NOTIFICATIONS_TOKEN_FILE`, with `NOTIFICATIONS_TOKEN` as an environment fallback); it must not be copied into provider configuration. The broker task's `pythonw.exe` must be the sibling of the interpreter with the updated `notifications` package, FastAPI, Uvicorn, and `agent_continuity` importable. Task Scheduler cmdlets must be available to the current user. The owner must also verify that the existing outbox task and interactive-user helper task are reachable with that same token.

After the broker host and token are ready, an authorized activation proceeds as follows: (1) preview all three provider fragments, the dedicated shortcut, helper/outbox task changes, and broker task; (2) resolve `agents.exe`/its Python entry point in the same Windows user environment visible to all providers; (3) verify registry and token access under each hook sandbox; (4) register/start the broker and confirm authenticated status/health; (5) confirm the existing outbox worker and interactive-user helper are reachable with the same token; (6) review/trust each provider's hook configuration (`/hooks` in Codex and AGY; Claude user-scope hook trust); then (7) install the three managed hook fragments and desktop/helper/outbox components. To roll back, remove only the LLMD managed hooks through `agents hooks uninstall -p <provider> -a`, remove the dedicated shortcut with `scripts-notify windows app-identity -r -a`, and uninstall helper/outbox tasks only if this activation created them. Stop the broker gracefully and remove its task only if this activation created it. The token is preserved unless an operator verifies that no remaining consumer needs it and separately removes the exact token file. Do not overwrite later unrelated settings; use `agents hooks rollback` only after checking the backup and drift preview.

After activation, verify one status notice from each provider in Notification Center, verify a resumed event clears only that agent's entry, and confirm each entry remains listed after its banner expires. These are interactive Windows acceptance checks. WSL2 forwarding and terminal click-to-focus remain unqualified.
