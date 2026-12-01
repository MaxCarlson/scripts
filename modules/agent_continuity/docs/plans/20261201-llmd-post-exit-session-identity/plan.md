# LLMD post-exit session identity correction

## Objective

Correct post-exit lifecycle handling so the menu is bound to the exact provider session that ran and exited, using freshly reconciled slot state. Preserve concurrency checks and effective invocation arguments across bootstrap and exit handling.

## Evidence and scope

- Base: `origin/main` at `d00ba4a7ad82fb94c6a8b17e994c838435fa750f` (GitHub comparison confirms current `main` is identical; local fetch is blocked by host Git/SSH sandbox access).
- Reproduction path: CLI `start` -> persisted launch -> simulated provider bootstrap -> captured-ID association -> simulated interactive provider exit -> menu option 4 to Claude.
- Current defect: `_run_pane_locked` returns its pre-bootstrap slot snapshot; `_switch_after_exit` reads the current session from that stale snapshot.
- Related audit: option 2/3 lifecycle updates, option 4 provider change, option 5 existing-agent transition, option 6 new-agent transition, Claude exit reconciliation, selection races, and profile-argument stripping into the menu.
- No production registry access or real provider execution.

## Approach

1. Add a deterministic failing end-to-end dispatcher CLI regression with guarded fake provider subprocesses.
2. Track and verify the exact executed session against a fresh slot read before offering or applying exit-menu actions.
3. Preserve lifecycle CAS guards across menu actions; refuse stale/absent associations instead of adopting another selection.
4. Return post-profile-filter invocation overrides to the menu without losing explicit user overrides.
5. Add coverage for bootstrap, exact resume, provider transition/Claude reconciliation, concurrent selection change, missing association, and the six menu branches as applicable.
6. Run focused tests, module qualification with 20 workers, Ruff and diff hygiene; publish the task branch if normal Git auth works.
