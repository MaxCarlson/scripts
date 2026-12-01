# LLMD agent lifecycle notifications

LLMD lifecycle hooks publish only bounded slot identity and status metadata to the authenticated local notifications broker. Provider prompts, assistant messages, transcript paths, tool arguments, and permission decisions are not accepted by the broker event model. Hooks return `{}` and fail open if LLMD or delivery is unavailable.

## Provider evidence

| Provider | Native evidence used | Status limits |
| --- | --- | --- |
| Codex | `PermissionRequest`, `PostModelRequest` failure, `Stop`, `UserPromptSubmit`, `SessionEnd` | `Stop` says the response stopped; its input has no background-task inventory. It is shown as “Response finished · input state unknown,” not “Awaiting input.” `stop_hook_active` suppresses a hook-driven continuation. The documented hook contract does not expose a Goal Mode completion flag. |
| Antigravity | `SessionStart`, `PreInvocation`, `PostToolUse` error, `Stop` | `Stop` is acted on only with `fullyIdle=true` and `continuationActive=false`. This proves no background command/asynchronous task remains per the hook contract, but not that a user prompt is awaited; the label remains “Response finished · input state unknown.” Native hooks document no approval or session-end event. |
| Claude Code | `PermissionRequest`, `Notification` (`permission_prompt`, `idle_prompt`, `agent_needs_input`), `StopFailure`, `Stop`, `SessionEnd`, `UserPromptSubmit` | `Stop` is suppressed for hook continuations and listed background work. `idle_prompt`/`agent_needs_input` are explicit input signals. `SessionEnd` reasons include clear/resume as well as exit, so the user-facing state records session end without claiming the process exited. |

The LLMD runtime inventory can prove an exact provider process is running only when its process/session evidence is complete and unambiguous. It does not prove a session is waiting for the operator. A confirmed terminal-launch process exit is persisted by existing dispatcher records, but is not currently connected to notification delivery; this remains an integration gap for Antigravity session-exit notifications. No approval or exit event is fabricated for Antigravity.

Provider contracts were checked against the official [Codex hooks](https://developers.openai.com/codex/hooks), [Antigravity hooks](https://antigravity.google/docs/hooks), and [Claude Code hooks](https://code.claude.com/docs/en/hooks) documentation on 2026-12-01. Hook configuration previews use the providers' current native formats and preserve unrelated entries. They do not activate hooks unless the explicit apply option is supplied.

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

Actual activation requires a separate authorization and coordination with `local_agent_bridge`, which owns provider configuration distribution. Windows desktop acceptance also requires a correctly registered Start Menu shortcut for the helper's AppUserModelID, an interactive user session, a running authenticated helper/broker, and checking that a test toast remains in Notification Center after its banner expires. Windows retention and user notification settings govern how long entries remain. WSL2 forwarding is not qualified by the offline tests; it needs an authorized interactive acceptance pass.
