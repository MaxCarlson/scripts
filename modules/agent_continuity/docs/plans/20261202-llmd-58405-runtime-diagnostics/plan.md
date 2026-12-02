# LLMD-58405 runtime reconciliation diagnostics

## Objective

Explain why `llmd doctor` returns an indeterminate runtime state without weakening exact provider/session matching or interpreting a missing process as proof of exit.

## Findings

- Read-only inspection of the two operator-reported slots found older `dispatcher_terminal_launches` rows still marked `launching`. Later exits were attached to different `launch_id` values, even when the native session and terminal identity matched. The existing per-launch provenance is insufficient to safely close the older rows, so this change does not rewrite registry history.
- A fresh read-only runtime snapshot found both exact Claude native-session invocations running and returned `IN USE` for both slots. The operator's earlier `UNKNOWN`/null report could not be reproduced from that later snapshot.
- The elevated process inventory took 19.867 seconds for 841 records; 164 records were inaccessible or raced in that probe. A separate instrumented pass took 20.151 seconds to consume 822 process records and reported 163 inaccessible/raced. Exact session argument matches were still obtained for both targets. This establishes a significant enumeration cost and partial completeness, but not why the earlier observation lacked evidence.
- The isolated non-elevated runner saw only eight processes and is not representative of the host inventory.

## Change

`llmd doctor` now reports safe, concrete `runtime_evidence` when state is `UNKNOWN` or `NOT OBSERVED`: identity or ownership checks skipped discovery, the exact observer returned no result, process inventory is partial/unavailable, or component evidence is incomplete. Evidence contains only safe source codes/counts and does not expose command lines, transcripts, or session metadata. A complete inventory without an exact process remains `NOT OBSERVED` and explicitly does not claim the session exited.

Package metadata and both `scripts_help` entrypoints are advanced to 2.5.5.

## Qualification

- Focused doctor tests cover partial evidence, absent observer output, and stable JSON identity.
- Run results and any runner limitations are recorded in the assignment handoff.
- Production registry was opened read-only; no registry, provider session, or hook state was changed.

## Remaining boundary

The prior `UNKNOWN` snapshot cannot be reconstructed from the present database because that runtime observation was not persisted. The two older launch rows remain unresolved until exact same-launch exit evidence or a separately validated reconciliation rule exists. The measured full process inventory is slow; changing enumeration strategy needs a separate completeness-preserving performance qualification.

## Launch-ID correlation follow-up

The IDs belong to two different identity domains. `launch_id` identifies a pending session-creation operation; `dispatcher_terminal_launches.launch_id` identifies one terminal invocation. A resumed invocation may have no pending launch ID, so a process exit could previously be recorded without a reference to its own terminal row. That is a correlation gap in new event provenance, not permission to associate the exit with an older invocation merely because its slot and native session match.

The continuation change adds a distinct `terminal_launch_id` to process-observation events when the exact terminal invocation is known. Before recording the event, LLMD checks that the terminal row matches the same slot, provider, environment and native session. The pending `launch_id` remains independent. The event does not close or rewrite older launch rows, and absence of a process remains insufficient evidence that a session exited.

The earlier `UNKNOWN` runtime observation was not persisted and is unrecoverable. Current runtime evidence and historical lifecycle evidence must therefore remain separate; this follow-up does not reconstruct the missing observation from a newer snapshot.
