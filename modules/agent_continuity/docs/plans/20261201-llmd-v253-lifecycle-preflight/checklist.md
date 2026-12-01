# Checklist

- [x] Reconcile current main into the feature branch; inspect conflicts and preserved AGY/recovery/workflow changes.
- [x] Add failing tests for validation-before-recovery and application-time identity/liveness revalidation.
- [x] Unify inherited resource digest and custom-path validation in preview, apply, replacement, and exit-menu launch paths.
- [x] Keep exact resume free of instruction replay and prevent launch/recovery side effects on failed preflight.
- [x] Bump and verify all LLMD 2.5.3 metadata.
- [x] Run focused tests and full applicable module suites.
- [x] Run Ruff and diff hygiene after the final source changes.
- [ ] Commit and publish only the feature branch; record exact SHA and remaining deployment gates.
