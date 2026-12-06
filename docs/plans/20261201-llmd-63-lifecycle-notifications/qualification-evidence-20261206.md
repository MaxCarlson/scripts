# LLMD-63 qualification evidence — 2026-12-06

This is a sanitized record of the changed-path tests and coordination check run for the offline LLMD-63 candidate. Raw Toolkit receipts were created under invocation-scoped temporary roots; this record preserves the relevant selectors, outcomes, and import provenance without machine-specific scratch paths.

## Validation boundary

- Toolkit revision: `e86b4f59108b6808a940f3010fde0a5c8770f531`.
- Interpreter: Python `3.12.10` at the existing Toolkit virtual environment; pytest `9.2.0`.
- Windows execution: Toolkit `test-consumer`, serial (`--workers 0`), managed headless process tree. Notifications package imports resolved under `modules/notifications`; Scripts Help imports resolved under `modules/scripts_help/scripts_help`.
- No dependencies were installed. No provider was executed, no production notification was delivered, and no hook or broker was activated.

## Durable outbox preference regression

The broker's durable outbox path had ignored `LLMD_NOTIFICATION_SUPPRESS_BANNER` and `LLMD_NOTIFICATION_SOUND` when rendering. The regression posts an authenticated lifecycle event, reads it from the real SQLite outbox, and observes the rendered notification through a guarded sink.

- RED run: `llmtk-20261206T181130-585593b3afd74b4690838749d62ed670-jcbh8uar`; exact selector `test_agent_lifecycle.py::test_outbox_lifecycle_delivery_honors_banner_and_sound_settings`; expected failure was `suppress_popup` false instead of true, with `sound_enabled` also observed as true.
- GREEN run: `llmtk-20261206T181215-089e7492648f4285891f6f13ed27bd94-zaguy8rs`; `test_agent_lifecycle.py`; 13 passed, imports verified.
- Source fix: shared environment preference parsing now feeds both immediate and outbox lifecycle rendering. Implementation commit: `f7c60a34f3929df8a35bb7af1bb4f3eafe60749b`.

## Notifications runnable selection

- Run: `llmtk-20261206T181242-4c075868830a42d9b8eed4a6ccdf49f8-xzbloifr`.
- Command shape: Toolkit `test-consumer --eligible-module notifications --package notifications --package-root modules/notifications --test-root modules/notifications/tests --workers 0`, with all 23 `test_*.py` files except `test_phase09_synthetic_e2e.py` selected using repeated `--file` arguments.
- Outcome: 240 passed, 1 skipped in 61.29 seconds; import provenance verified. The skip follows the interactive-desktop policy.
- The excluded synthetic E2E imports `pyotp`, `remote_control`, and `scheduler`; these were absent from the approved Toolkit environment in the recorded dependency check. The test is a Scheduler → Notifications → Remote Control acknowledgement integration, so the absent cross-module dependencies cannot be silently replaced or waived for complete-suite qualification.

## Scripts Help evidence for Agent #3

- Successful run: `llmtk-20261206T181513-91c812d671db4d1abe0e37cf9df742b2-m4jg_c4t`; 72 passed, 1 skipped in 19.18 seconds.
- Exact Toolkit invocation:

  ```text
  python -m toolkit_cli.cli test-consumer --eligible-module scripts_help --consumer-worktree C:\Users\mcarls\.codex\worktrees\7b8a\scripts --package scripts_help --package-root modules/scripts_help/scripts_help --test-root modules/scripts_help/tests --python C:\Users\mcarls\src\llm-agent-toolkit\.venv\Scripts\python.exe --workers 0 --temporary-root <external temp> --file scripts_help_test.py --file browser_tui_test.py --file registry_ag_test.py --file pwsh_integration_test.py --json
  ```

- Import provenance: verified; `scripts_help` resolved to `modules/scripts_help/scripts_help/__init__.py`, matching the explicit package root. The single skip was `pwsh_integration_test.py` because the adjacent `W11-powershell` repository is absent.
- An earlier invocation, `llmtk-20261206T181454-318b8dccfa354c76bdc4c8bd8953c19a-u2dzj7kb`, incorrectly supplied `modules/scripts_help` as package root. It imported the wrapper directory as a namespace package and failed collection for three tests. The corrected nested root above passed; the failed attempt is an invocation error, not a source failure.

## Static check

- Ruff `0.15.12` resolved from the existing Python 3.12 user Scripts directory; no installation was performed.
- Command: `ruff check modules/notifications/notifications/agent_lifecycle.py modules/notifications/notifications/ingest.py modules/notifications/notifications/outbox.py modules/notifications/tests/test_agent_lifecycle.py --output-format concise`.
- Result: exit code 0, `All checks passed!`; `git diff --check` also passed.
- Ruff remains absent from the approved Toolkit virtual environment; this is local changed-file lint evidence, not a claim of wider test qualification.

## Remaining limits

- Complete Notifications qualification still requires Toolkit-owned `pyotp`, `remote_control`, and `scheduler` dependencies in the approved environment; no installation is authorized in this assignment.
- Agent Continuity evidence (752 passed), impacted lifecycle selection (127 passed), and earlier qualification remain reusable where source inputs are unchanged.
- Windows setup, task registration, hook trust/activation, live provider execution, actual toast delivery, persistent Notification Center acceptance, WSL2 forwarding, and main integration remain unperformed and gated.
