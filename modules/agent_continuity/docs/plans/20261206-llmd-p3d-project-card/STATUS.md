# P3D Stage 1 Dispatcher-Owned Offline Project-Card Host Integration — STATUS

- **Branch:** `feature/llmd-p3d-project-card-20261206`
- **Base `main`:** `a4067e70257cd925e4f8290979000152ff2aba46` (`agent-continuity` `2.7.0`)
- **Initial candidate:** `0269eb120bdb55501fc83fe8a2bc2e7a1f28c806` (`729 passed in 94.23s`, `workers=4`)
- **Knowledge-Memory dependency candidate:** `430a706796a535cf0e5240e182bab0079a9f7656` (`feat/agent-memory-p3d-stage1-20261202`, offline qualification `672a094`)
- **State:** `OFFLINE-QUALIFIED` (synthetic fixtures only; `main` merge and live activation remain gated)

## GUI Review Corrections Applied (post-`0269eb12` and post-`dca22cba`)

1. **Authoritative final submission boundary (`dispatcher.py`, `dispatcher_cli.py`, `project_card_host.py`):**
   - `DispatcherService.mark_project_card_submitted(...)` now requires both `p3d_card_disclosure_reserved` and `p3d_card_disclosure_prepared` events for the exact `(slot_id, launch_id, provider, environment_id)`, verifies every bound field on `advisory_result` (`host_reservation_id`, `slot_id`, `provider`, `environment_id`, `project`, `principal_id`, `policy_id`, `policy_digest`, `grant_digest`, `canonical_repo_path`, `bound_repo_path`, `confirmed_native_session_id`), and revalidates the live slot, pending launch, project assignment, canonical repository/worktree binding, and current `project_card_policy` + immutable `grant_digest`/`policy_digest` under `_mutation_lock(self.home_dir)` immediately before emitting `p3d_card_disclosure_submitted` (`status="submitted_uncertain"`).
   - Missing, substituted (cross-launch), mismatched, consumed, or replayed preparations are rejected and durably closed with `p3d_card_disclosure_omitted` (`status="revoked"`).
   - If revalidation fails at submission time, `dispatcher_cli._execute_launch` omits the advisory from the launch payload without weakening mandatory `workflow_prep`.
2. **Fresh reauthorization, immutable policy/grant digests & binding comparison (`dispatcher.py`, `project_card_host.py`):**
   - Added deterministic SHA-256 `HostProjectCardGrant.grant_digest` and `HostProjectCardPolicy.policy_digest` properties and recorded them in `ProjectCardAdvisoryResult` and metadata events.
   - `_validate_project_card_scope_locked(...)` now checks `expected_policy_digest` and `expected_grant_digest` in addition to `expected_policy_id`, `principal_id`, `assigned_project`, and `latest_assignment["canonical_repo_path"]`, so narrowing repository grants with an unchanged `policy_id` fails closed (`policy_grant_changed`).
3. **Delivery capability validation & consistent accounting (`dispatcher_cli.py`):**
   - Moved `native_allocation_qualification` evaluation upstream of `prepare_execution_project_card_advisory(...)` and added `delivery_supported` gating.
   - Native AGY allocation (`provider == "agy"` with `native_allocation_qualification is not None`) rejects instruction/prompt delivery; optional P3D advisory retrieval is skipped/omitted without breaking an otherwise valid AGY native allocation launch.
   - Codex native allocation (`provider == "codex"` with `native_allocation_qualification is not None`) now accounts `mark_project_card_submitted(..., status="submitted_uncertain")` before setting `_ONE_TIME_PROMPT` / spawning, and `confirm_project_card_native_session(...)` on exact PID confirmation.

## Verification Receipts (Post-Correction)

- **Focused P3D suite (`workers=0`):**
  - Command: `llmtk test-consumer --eligible-module agent_continuity --consumer-worktree C:\Users\mcarls\src\scripts\.worktree\llmd-p3d-project-card-20261206 --package agent_continuity --package-root C:\Users\mcarls\src\scripts\.worktree\llmd-p3d-project-card-20261206\modules\agent_continuity --test-root C:\Users\mcarls\src\scripts\.worktree\llmd-p3d-project-card-20261206\modules\agent_continuity\tests --python C:\Users\mcarls\src\llm-agent-toolkit\.venv\Scripts\python.exe -f project_card_host_test.py --workers 0 --temporary-root C:\Users\mcarls\AppData\Local\Temp\llmtk-test-consumer -j`
  - Run ID: `llmtk-20261206T175039-ba6aa086d45f48e499402711edc16c5d-q0ntdol9`
  - Result: `exit_code: 0`, `9 passed in 62.60s (0:01:02)`, `import_provenance.verified: true`
- **Full `agent_continuity` suite (41 test files, `workers=4`):**
  - Command: `llmtk test-consumer --eligible-module agent_continuity ... -f <all 41 *_test.py> --workers 4 --temporary-root C:\Users\mcarls\AppData\Local\Temp\llmtk-test-consumer -j`
  - Run ID: `llmtk-20261206T175152-affb41fdd2d744d98099904c02ae24ff-vao7zbk0`
  - Result: `exit_code: 0`, `732 passed in 585.16s (0:09:45)`, `0` failed, `0` skipped, `import_provenance.verified: true`
- **Diff hygiene:** `git diff --check` -> `exit_code: 0`.

## Remaining Gates

- Independent Agent-Environment review of the corrected candidate.
- Knowledge-Memory Stage 1 (`project_card.py` at `430a706796a535cf0e5240e182bab0079a9f7656` or qualified successor) merge/publish in `llm-agent-toolkit`.
- Operator `P3D-G1` privacy matrix acceptance and explicit production grants/project assignments.
- Explicit operator `main` merge authorization (`feature/llmd-p3d-project-card-20261206` remains unmerged).
