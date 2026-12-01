# Checklist

- [x] Reproduce stale identity through CLI start, simulated bootstrap, provider exit, and menu option 4.
- [x] Correct exact-session refresh and fail closed on post-exit selection changes or missing association.
- [x] Preserve profile-stripped menu overrides and audit all six post-exit actions.
- [x] Cover exact resume, provider transition including Claude reconciliation, absent association, and concurrent selection changes.
- [x] Run focused regressions and applicable module qualification with 20 workers.
- [x] Run Ruff and diff hygiene; inspect task-only diff.
- [ ] Commit and publish branch using normal Git; if unavailable, report the exact host command.
