# Checklist

## Infrastructure

- [x] Keep lifecycle notices on the existing notifications broker and Windows helper.
- [x] Add stable per-slot tag/group, replacement, targeted removal, sound toggle, banner suppression, and bounded privacy-safe fields.
- [x] Verify reversible Start Menu shortcut registration, persisted AUMID readback, and identity-checked rollback in a disposable directory.
- [ ] Verify interactive Notification Center retention and WSL2 forwarding after separately authorized activation.
- [x] Qualify stable/repeated per-slot identity, distinct concurrent slot identities, malformed metadata, unavailable delivery, and targeted removal with simulated events and guarded sinks.

## Provider adapters and configuration

- [x] Codex adapter and reversible config preview/apply/remove/rollback.
- [x] Antigravity adapter and reversible config preview/apply/remove with native matcher schema.
- [x] Claude Code adapter and reversible settings preview/apply/remove with unrelated settings preserved.
- [x] Exact provider/environment/session-to-active-slot matching; reject stale/ambiguous IDs.
- [x] Run offline provider event and config round-trip tests for all three provider adapters.
- [x] Record native evidence gaps without fabricating Antigravity approval/session-end signals or Codex background/goal completion.

## Delivery

- [x] Run the complete notifications suite and focused module checks; fix failures.
- [x] Run the complete Agent Continuity suite after correcting two stale assertions.
- [x] Review task-only diff and final repository status.
- [ ] Commit the main reconciliation and task changes, then push this feature branch only; do not merge or install.
- [ ] Provide activation and interactive acceptance requirements, including WSL2 forwarding qualification.
