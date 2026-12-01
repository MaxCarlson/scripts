# LLMD workflow resource discovery and initialization reliability

**Goal:** Make workflow previews and new-session execution resolve the same complete, digest-verified resource bundle from the installed bridge interpreter, and fail before reserving a launch when that bundle is unavailable.

**Architecture:** Keep the schema-v1 `local_agent_bridge.workflow_resources` API authoritative. LLMD first uses its current interpreter; when the module is absent, it may call an explicitly configured interpreter or resolve the interpreter from the Toolkit-managed launcher on PATH and invoke the documented read-only resolver CLI. Validate selection, resource order/IDs/paths, and exact bytes before preparing a prompt. Share preparation logic between preview and execution; previews expose only IDs, paths, digests and safe errors, never instruction text.

**Tech stack:** Python 3.12, pytest, packaged `local_agent_bridge` schema-v1 resolver, subprocess argument arrays (no shell).

## Constraints

- Preserve checkpoint `9faa3a7d5a636b48c1723a064444a6fec4ec0279` and branch `fix/llmd-252-mixed-schema-recovery`.
- Do not modify Toolkit, AGY settings translation, production registry/install, provider state, or Agent #4's AGY launch-preflight.
- Keep exact-session resume from replaying initialization; retain instruction snapshots, replacement authorization, and fail-closed no-partial-delivery behavior.
- Do not expose instruction content in previews, errors, persisted metadata, or logs.
- Before an apply creates a pending launch, block a non-ready selected workflow bundle. Revalidate the exact bundle under the existing execution path before any provider bootstrap or native allocation.
- Document, but do not independently reorder, automatic pending-session recovery; its association is committed before destination preview validation and must be coordinated with Agent #4's launch-order correction.

## Approaches considered

1. Install or add a package dependency so the resolver imports in LLMD's interpreter. Rejected: the qualified Toolkit package is installed in a separate managed virtualenv and its wheel is unpublished; mutating production dependencies is outside scope.
2. Copy workflow files or add a second LLMD-owned manifest. Rejected: it duplicates Toolkit ownership and risks stale bytes.
3. Keep direct API import and use the documented resolver CLI through a configured or Toolkit-managed bridge interpreter when needed. Chosen: it preserves Toolkit ownership and works with the installed interpreter observed on this host.

## Confirmed evidence

- Installed `llmd` resolves to `C:\Users\mcarls\src\scripts\.venv\Scripts\llmd.exe`; its Python and `agent-continuity` are 2.5.1, and `local_agent_bridge` is not importable there.
- Toolkit venv `C:\Users\mcarls\src\llm-agent-toolkit\.venv\Scripts\python.exe` imports `local_agent_bridge` 3.9.0 from Toolkit commit `4c5c1a3a708eb23fa2053af971a201c4f8a90e04`.
- The installed resolver returns `workflow.common` and `workflow.handoff` in order; API content hashes equal the packaged file hashes: `2ae4a56628e9c726c7196448b31f35d1b0152a2231cee17093624d9babbf1232` and `e65f47a9749384a6e42949db8458947ef3e8a8ad1350c7bbb67467fcfd6232bf`.
- Toolkit manifest documents schema-v1 API and CLI. Its qualification record says a local 3.9.0 wheel included resource bytes exactly; that package evidence does not establish visibility from LLMD's interpreter.
- The current LLMD preview only checks provider support/custom files. Runtime preparation resolves the bridge after reservation and fails if its import is unavailable.

## Work plan

1. Add failing adapter tests for configured/managed bridge interpreter use, exact resolver bundle validation, and stable resource IDs/paths.
2. Add a pure dispatcher workflow-preparation preview path and fail-closed resource manifest validation shared with execution.
3. Make start, new-provider switch, and reviewer creation previews resource-specific; gate applying launches before reservation. Keep text out of output and retain execution-time revalidation.
4. Verify exact-session resume and instruction snapshot/replacement tests remain unchanged; document the automatic recovery ordering dependency for later AGY hotfix integration.
5. Run focused and full `agent_continuity` suites, Ruff, diff/version checks; commit and push this branch only.
