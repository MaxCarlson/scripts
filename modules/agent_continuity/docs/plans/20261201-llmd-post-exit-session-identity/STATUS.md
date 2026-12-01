# Status

- Branch: `fix/llmd-post-exit-session-identity`
- Base: `d00ba4a7ad82fb94c6a8b17e994c838435fa750f` (`origin/main`, confirmed identical to remote main by read-only GitHub comparison).
- State: Corrected candidate is implemented and qualified. The real CLI bootstrap-to-exit reproduction is covered with guarded provider subprocesses; menu actions use the exact exited session and refreshed slot state, and stale associations fail closed.
- Gates: no main merge, production installation or mutation, live provider execution, notification work, or native allocation activation.
- Validation: `pytest -n 20 -q` in `modules/agent_continuity` completed successfully (630 collected; 100%, exit 0). `pytest -n 20 -q` in `modules/scripts_help` previously passed 72 tests with one environment-dependent skip. Ruff, `git diff --check`, and 2.5.4 metadata consistency passed. Focused tests cover bootstrap-to-menu identity, AGY-to-historical-Claude switch, profile argument stripping, lifecycle race refusal, lifecycle CAS, native-allocation acknowledgment identity, Claude reconciliation, and new-agent source revalidation.
- Production registry: read-only SQLite connection opened, but querying its schema failed with `unable to open database file`; no production records were inspected or changed.
- Next: review task-only diff, commit, and publish this feature branch through ordinary Git.
