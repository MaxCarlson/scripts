# P3D Stage 1 Dispatcher-Owned Offline Project-Card Host Integration — STATUS

- **Branch:** `feature/llmd-p3d-project-card-20261206`
- **Base `main`:** `7e3cfc98c6d7d29f786ed047c1fec43b0686a2f0` (`agent-continuity` `2.8.1`, reconciled from `a4067e70`)
- **Initial candidate:** `0269eb120bdb55501fc83fe8a2bc2e7a1f28c806` (`729 passed in 94.23s`, `workers=4`)
- **Knowledge-Memory dependency candidate:** `970eae2d38df2607db55a73d208b8301af05e7ac` (docs-only tip after tested source/test `1226bade4bf2e094698275f80e4e1903644f9a21`, `feat/agent-memory-p3d-stage1-20261202`; verified `project_card.py` delta vs `430a7067` only adds internal `_ContextEnvelopeTooSmall` retry, preserving `ProjectCardSession` / `ProjectCardDisclosure` host contract; Agent-Environment `origin/main` `e16b3cd` `session_context.py` compatible)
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

## Verification Receipts (Post-Correction & `2.8.1` Main Reconciliation)

- **Full `agent_continuity` suite on reconciled clean commit `983e69b7` (44 test files, `workers=4`):**
  - Run ID: `llmtk-20261206T233208-74e26c7adf974296966aed674de82855-nuimc4ur`
  - Result: `786 passed in 107.83s (0:01:47)`, `0` failed, `0` skipped, `exit_code: 0`, `import_provenance.verified: true`
- **Independent A1 review of `983e69b7` (`794c2982`):** `APPROVED` (no blocking findings).
- **Focused P3D + reliability suite (`workers=0`, pre-commit merged tree):**
  - Run ID: `llmtk-20261206T232915-b5a47ca3dc134f2684ddf6b5fd25128e-n6gw_i7d`
  - Result: `exit_code: 0`, `import_provenance.verified: true`
- **Prior pre-reconciliation (`ae98cf0e`) receipts:**
  - Focused P3D suite (`workers=0`): `llmtk-20261206T175039-ba6aa086d45f48e499402711edc16c5d-q0ntdol9` (`9 passed in 62.60s`, `exit_code: 0`, `import_provenance.verified: true`)
  - Full `agent_continuity` suite (41 test files, `workers=4`): `llmtk-20261206T175152-affb41fdd2d744d98099904c02ae24ff-vao7zbk0` (`732 passed in 585.16s`, `0` failed, `0` skipped, `import_provenance.verified: true`)
- **Diff hygiene:** `git diff --check main..983e69b7` -> `exit_code: 0`.

## Remaining Gates

- Independent Agent-Environment review of the reconciled candidate.
- Knowledge-Memory Stage 1 (`project_card.py` at `1226bade4bf2e094698275f80e4e1903644f9a21` / `970eae2d38df2607db55a73d208b8301af05e7ac` or qualified successor) merge/publish in `llm-agent-toolkit`.
- Operator `P3D-G1` privacy matrix acceptance and explicit production grants/project assignments.
- Explicit operator `main` merge authorization (`feature/llmd-p3d-project-card-20261206` remains unmerged).
