# LLMD v2.5.3 Lifecycle Preflight

## Scope
Reconcile released v2.5.2 lifecycle and workflow-resource work with the verified AGY hotfix on current main, then correct pending-session recovery ordering and inherited resource preflight. Keep all work on `fix/llmd-252-mixed-schema-recovery`; no main merge, deployment, production registry mutation, live provider execution, or native allocation activation.

## Work stages
1. Reconcile `origin/main` at `6db7da9f9a88bbc10b6d14ae1af639d1cc154e52` into the feature branch. Preserve the full AGY translation, permission boundaries, deduplicated directories, launch preflight tests, mixed-schema recovery, and Toolkit workflow resolver integration.
2. Add regressions proving continue preview/apply validate cwd/settings/resources before recovery mutation and revalidate stopped identity and selection before resume. Cover invalid cwd, invalid settings, selection races, repeat recovery, and uncertain liveness.
3. Pass historical workflow digest expectations into preview and unify inherited custom resources, replacement gates, and exit-menu new-provider launches with execution-time resolution.
4. Bump LLMD package/module/help registry metadata to 2.5.3 and update this plan with results.
5. Run focused regressions, then complete applicable agent_continuity, terminal_launcher, and scripts_help suites plus Ruff and diff hygiene. Use disposable registries and guarded subprocesses only.

## Acceptance evidence
- Candidate preserves all v2.5.2 recovery/workflow changes and AGY hotfix behavior.
- Invalid or conflicting preflight does not mutate pending association, create another launch reservation, or partially deliver instructions.
- Application revalidates exact pending identity, selected slot state, and stopped-session evidence.
- Preview and execution enforce the same resource identity and digest contract; exact resume does not replay instructions.
- Release metadata is consistently 2.5.3; applicable tests and static checks pass.
- Publish only the feature branch; deployment remains unauthorized.
