# LLMD-64 checklist

- [x] Reserve feature number and identify ownership boundaries.
- [x] Create isolated worktree from current main.
- [x] Update Dispatcher roadmap with LLMD-64 and LLMD-65 contracts.
- [x] Define normalized skill identity, revision, evidence, attribution, and coverage types.
- [x] Implement deterministic event IDs and content-free payload validation.
- [x] Implement existing `scan_state` cursor API with file-incarnation anchors and replay-safe event publication.
- [x] Add bounded JSONL scanning and reject unrecognized source schemas without advancing their cursor.
- [x] Attribute by exact historical activation timestamp; preserve ambiguous/unattributed cases and reconstruct historical GUI/agent identity from events.
- [x] Implement `llmd skills` list, coverage, sync preview/apply status, and filters.
- [x] Register and document CLI; bump package and registry versions consistently to 2.6.0.
- [x] Add tests for positive, negative, replay, malformed input, privacy, historical transfer, and filtering.
- [x] Static-review changed code; focused consumer-boundary qualification: 20 skill/CLI/help/version tests passed.
- [x] `scripts_help` registry/help selection: 59 passed.
- [x] Full four-worker `agent_continuity` attempt: 642 passed, 6 failed; four failures reproduced on clean baseline or explained by using the Toolkit interpreter, and two stale candidate assertions were fixed with focused green rerun. Do not treat as a fully green release suite.
- [ ] Obtain an existing intended consumer interpreter and resolve shared Windows stream/relay boundary failures before full release qualification.
- [ ] Implement native ingestion only against a verified fixture-backed provider event contract; until then report Codex, AGY, and Claude coverage as unsupported.
- [ ] Review Agent #6 provider-event contract when published, then complete task-only diff review and publish the feature branch with the remaining limitations stated.
