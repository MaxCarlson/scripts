# LLMD agent lifecycle notifications

LLMD lifecycle hooks publish bounded slot/status fields plus exact environment, native-session, and activation provenance to the authenticated local notifications broker. Provenance is internal ordering and current-activation evidence; it is not rendered in a toast. Provider prompts, assistant messages, transcript paths, tool arguments, and permission decisions are not accepted by the broker event model. Hooks return `{}` and fail open if LLMD or delivery is unavailable. The broker persists events in the existing SQLite journal/outbox; the existing outbox dispatcher retries helper delivery and drops superseded slot states before replay.

## Provider evidence

| Provider | Native evidence used | Status limits |
| --- | --- | --- |
| Codex 0.172.0 | `PermissionRequest`, failed `PostModelRequest`, `Stop`, `UserPromptSubmit`, `SessionEnd` | `PermissionRequest` means approval is required. `SessionEnd` is the explicit main-thread exit event. `Stop` marks a stopped response only; it is shown as “Response finished · input state unknown,” never “Awaiting input.” `stop_hook_active` suppresses hook-driven continuation notices. The documented contract has no explicit Goal Mode/background-task inventory. |
| Antigravity 1.5.21 | `SessionStart`, `PreInvocation`, failed `PostToolUse`, `Stop` | `Stop` is used only with documented `fullyIdle=true` and `continuationActive=false`. `fullyIdle` confirms no background commands/asynchronous tasks remain, but does not establish that a user prompt is awaited; label stays uncertain. Native hooks do not document approval or session-end events. |
| Claude Code 2.1.333 | `PermissionRequest`, `Notification` (`permission_prompt`, `idle_prompt`, `agent_needs_input`), `StopFailure`, `Stop`, `SessionEnd`, `UserPromptSubmit` | `PermissionRequest` and `permission_prompt` are approval signals. `idle_prompt`/`agent_needs_input` are explicit operator-input signals (the former is delayed and suppressed while background agents run). `Stop` is suppressed during hook continuation or listed background tasks/crons. `SessionEnd` reasons `clear`/`resume` clear stale waiting state; `logout`, `prompt_input_exit`, and `other` are session exit; unknown reasons are ignored. |

Current activation is checked against the latest LLMD registry row when the broker accepts an event. The notification journal orders same-slot states by activation sequence and timestamp; the outbox worker suppresses superseded items. The dispatcher records terminal-launch process exits, but this notification branch does not consume them. That is a complementary source for some managed launches, not complete evidence for attached sessions, so Antigravity session-exit notifications remain unsupported until the dispatcher owner defines a reliable interface. No approval or exit event is fabricated for Antigravity.

Provider contracts were checked against the official [Codex hooks](https://developers.openai.com/codex/hooks), [Antigravity hooks](https://antigravity.google/docs/hooks), and [Claude Code hooks](https://code.claude.com/docs/en/hooks) documentation on 2026-12-01. The installed versions were read from package/CLI metadata without invoking a provider turn. Hook configuration previews use current native formats and preserve unrelated entries; they do not activate hooks unless `--apply` is supplied.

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

The helper remains the existing non-elevated `ScriptsNotificationsToastHelper` logon task (loopback port 1238). The broker and outbox worker use the existing SQLite database and dispatcher; the retry task is `ScriptsNotificationsOutboxDispatcher`. No new permanent task is introduced for the LLMD identity. The broker endpoint defaults to `http://127.0.0.1:1236`; the hook and helper share the token file at `%USERPROFILE%\.scripts\notifications\secrets\broker-token` unless `NOTIFICATIONS_TOKEN_FILE` overrides it. `NOTIFICATIONS_TOKEN` is an environment fallback and secrets must not be embedded into hook JSON.

Preview the reversible setup before requesting activation:

```powershell
scripts-notify windows app-identity -j
scripts-notify windows install -j
scripts-notify outbox task install -j
```

The app-identity command's `-a/--apply` creates a per-user Start Menu shortcut with AUMID `MaxCarlson.LLMD.AgentNotifications`; `-r/--remove` previews removal and `-r -a` removes only the dedicated shortcut whose target, arguments, and AUMID match. Microsoft requires the matching Start Menu shortcut for desktop toast delivery ([AUMID registration](https://learn.microsoft.com/en-us/windows/win32/shell/enable-desktop-toast-with-appusermodelid)). Applying `windows install` or `outbox task install` is separately gated and must not be bundled with hook installation.

The existing helper task and outbox retry task can be previewed, installed, and removed independently. Repository inspection found no production runner or scheduled task that hosts `create_ingest_app` on the broker endpoint (`127.0.0.1:1236`); the route is currently exercised in-process by tests. Therefore the broker is a deployment blocker: before activation, identify and qualify an existing host or add a coordinated host through the owning service/integration repository. Do not create another permanent service as part of shortcut setup. Token creation/distribution and host startup must be included in that host's reversible setup and rollback.

`local_agent_bridge` owns config distribution. Toolkit's current setup manages Codex/AGY resources and Claude resources only when `-c claude` is explicit; its Claude permission contribution is opt-in and shares `<claude-dir>/settings.json`. It explicitly forbids deploying the archived `dotfiles_llms/claude/settings.json`. Required Toolkit integration is to own managed hook fragments for Codex `%CODEX_HOME%\hooks.json` (default `%USERPROFILE%\.codex\hooks.json`), AGY `%USERPROFILE%\.gemini\config\hooks.json`, and Claude `%CLAUDE_CONFIG_DIR%\settings.json` (default `%USERPROFILE%\.claude\settings.json`) through its preview/apply/receipt/rollback path. Claude hook merge must preserve the bridge's permission settings and all user entries. Agent Continuity continues to provide the adapter command and managed marker; Toolkit must not copy hook text into its archived Claude template.

Before Toolkit implementation, verify that its managed commands resolve `agents.exe` or the intended Python entry point for every provider process, and that the provider hook sandbox can read the selected LLMD registry and notification token paths. Codex and Antigravity hook trust must be reviewed in their hook UI; Claude hook trust must be reviewed in its user settings. Hook payloads contain only the bounded lifecycle fields and exact native-session provenance. The broker token is read at runtime from `%USERPROFILE%\.scripts\notifications\secrets\broker-token` (or `NOTIFICATIONS_TOKEN_FILE`, with `NOTIFICATIONS_TOKEN` as an environment fallback); it must not be copied into provider configuration. The owner must also verify that the existing outbox task and interactive-user helper task are reachable with that same token.

After a broker host and token are ready, an authorized activation proceeds as follows: preview all three provider fragments and all Windows task/shortcut changes; resolve `agents.exe`/its Python entry point in the same Windows user environment visible to all providers; verify registry and token access under each hook sandbox; confirm the broker, outbox task, and user-session helper are reachable with the matching token; review/trust each provider's hook configuration (`/hooks` in Codex and AGY; Claude user-scope hook trust); then install the three managed hook fragments, shortcut, existing helper task, and outbox task in that order. To roll back, remove only the LLMD managed hooks through `agents hooks uninstall -p <provider> -a`, remove the dedicated shortcut with `scripts-notify windows app-identity -r -a`, and uninstall helper/outbox tasks only if this activation created them. Stop broker hosting only if the activation created it. Do not overwrite later unrelated settings; use `agents hooks rollback` only after checking the backup and drift preview.

After activation, verify one status notice from each provider in Notification Center, verify a resumed event clears only that agent's entry, and confirm each entry remains listed after its banner expires. These are interactive Windows acceptance checks. WSL2 forwarding and terminal click-to-focus remain unqualified.
