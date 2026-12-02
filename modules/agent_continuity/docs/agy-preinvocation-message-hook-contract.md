# AGY PreInvocation message hook contract

This contract lets Agent-Environment distribute the standalone LLMD-65 message adapter. It does not authorize installation or activation. Agent-Environment owns preview, merge, backup, apply, drift detection, removal and rollback of provider configuration; it must preserve unrelated hook entries.

## Invocation

Invoke the installed LLMD executable with the dedicated command:

```text
"<absolute-path-to-llmd.exe>" --home "<resolved-agent-continuity-home>" agy-preinvocation-hook
```

The command reads one bounded JSON event from stdin and writes one JSON object plus a newline to stdout. Resolve both paths before writing the provider fragment. `--home` must name the same LLMD registry used by `llmd send`; omit it only when the managed environment reliably supplies the matching `AGENT_CONTINUITY_HOME`.

## Antigravity configuration fragment

Antigravity App, CLI, and IDE use the global config file `~/.gemini/config/hooks.json`. The CLI does not load hooks from `~/.gemini/antigravity-cli/settings.json`. Merge this key into the existing top-level hook map and preserve all unrelated values:

```json
{
  "llmd-65-message-inbox": {
    "enabled": true,
    "PreInvocation": [
      {
        "type": "command",
        "command": "\"<absolute-path-to-llmd.exe>\" --home \"<resolved-agent-continuity-home>\" agy-preinvocation-hook",
        "timeout": 30
      }
    ]
  }
}
```

The 30-second hook timeout bounds the provider-side wait. Validate the resolved executable, registry access, command quoting, and hook trust in a disposable configuration preview before activation. Do not combine this message hook with LLMD-63 observational notification hooks.

## Input and identity

The adapter requires `hookEventName="PreInvocation"`, non-negative integer `invocationNum` and `initialNumSteps`, and a bounded non-empty `conversationId`. Antigravity documents the conversation ID as the unique active conversation identifier. The adapter treats it as an opaque exact native session ID; it does not infer identity from GUI alias, agent name, cwd, workspace path, transcript path or prompt text. It scans current LLMD slots for that AGY session and fails closed unless exactly one current slot matches. LLMD then resolves the authoritative `RecipientSnapshot` and the existing consumer revalidates the activation ID/sequence, process identity, terminal launch/session and current native session before claim and injection.

`workspacePaths`, `cwd`, `lastUserInput`, `transcriptPath`, `artifactDirectoryPath`, `modelName` and unknown future fields are ignored. In particular, transcript contents are never opened. Current Antigravity hook payloads do not provide LLMD `slot_id`, `environment_id`, activation ID/sequence, provider PID/start token, terminal launch ID or terminal session ID; LLMD obtains those from its registry and runtime observation instead. If those current records or exact runtime evidence are unavailable, no message is claimed for injection.

## Output, claims and privacy

- No eligible recipient or no queued message: `{}`.
- One claimed message: `{"injectSteps":[{"userMessage":"<queued message body>"}]}`.
- Invalid payload or unavailable identity/storage: `{}` and a fixed diagnostic code on stderr. No prompt, transcript, message body, session ID, path or exception text is written to stderr.
- Input is capped at 64 KiB; LLMD message bodies already have a 16 KiB limit.
- `consume_agy_preinvocation` performs the atomic slot claim and final exact revalidation. The store's `queued_deliveries_for_slot` returns rows that are already claimed; consumers must use the returned `claim_id` and must not call `claim_recipient` for those rows. It finalizes injection as `uncertain` before returning the native output. Antigravity does not confirm consumption of that output, so later hook calls do not automatically re-inject it. Do not add a second claim, inbox, acknowledgment or retry path.

The command is strictly a message-delivery consumer. It does not publish a `ProviderObservationEvent`, call the notification broker, alter permissions or start a model turn.

## Ownership and acceptance limits

- Agent #3 owns the LLMD-65 message store, claim and transport semantics; this adapter uses their existing APIs.
- Agent-Environment owns native hook configuration distribution and rollback.
- Agent #6 owns this exact-session adapter and its offline qualification.
- The provider does not expose LLMD activation/terminal/process identity fields in its native hook payload. Those are resolved locally; live provider trust and exact installed-command access still require Agent-Environment's separate acceptance.
- No live Antigravity activation or provider-consumption confirmation is part of this branch.

Native contract reference: [Google Antigravity Hooks](https://antigravity.google/docs/hooks) (`PreInvocation`, hook handler command/timeout, global config path and stdin/stdout JSON schema).
