# Checklist

## Infrastructure

- [x] Keep lifecycle notices on the existing notifications broker and Windows helper.
- [x] Add stable per-slot tag/group, replacement, targeted removal, sound toggle, banner suppression, and bounded privacy-safe fields.
- [ ] Verify Windows AUMID registration/shortcut readiness; interactive desktop acceptance is gated.
- [x] Qualify stable/repeated per-slot identity, distinct concurrent slot identities, malformed metadata, unavailable delivery, and targeted removal with simulated events and guarded sinks.

## Provider adapters and configuration

- [x] Codex adapter and reversible config preview/apply/remove/rollback.
- [x] Antigravity adapter and reversible config preview/apply/remove with native matcher schema.
- [x] Claude Code adapter and reversible settings preview/apply/remove with unrelated settings preserved.
- [x] Exact provider/environment/session-to-active-slot matching; reject stale/ambiguous IDs.
- [x] Run offline provider event and config round-trip tests after the final edits.
- [x] Record native evidence gaps without fabricating Antigravity approval/session-end signals or Codex background/goal completion.

## Delivery

- [x] Run Ruff and focused module tests; fix failures.
- [x] Review task-only diff and final repository status.
- [ ] Commit and push this feature branch only; do not merge or install.
- [ ] Provide activation and interactive acceptance requirements, including WSL2 forwarding qualification.
