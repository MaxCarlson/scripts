# Command History Bootstrap and Release Readiness

**Branch:** `feat/cmds-release-readiness-20261215`
**Base:** scripts PR #48 merge, `79bff832e9a21ba1e79a50fb9c7dab3148e53aaf`
**Goal:** keep scripts bootstrap aligned with the command-history runtime contract and block use of unpublished mandatory dependencies.

## Status

- [x] Bootstrap with merged local wheels from the dedicated wheelhouse; verify pip check, versions, CLI, and append-only sample recording in a temporary database.
- [x] Raise shared script-logging and termdash minimums and update the validation target for script-logging 0.1.3.
- [x] Add a release-readiness check for public compatible versions and mock coverage for missing, yanked, and unavailable PyPI releases.
- [ ] Run focused tests through Toolkit's qualified windowless consumer validator.
- [ ] Commit and push the feature branch.

Existing history remains at `%LOCALAPPDATA%\ScriptsToolkit\invocations.sqlite3`; the recording smoke uses a separate `%TEMP%` database.
