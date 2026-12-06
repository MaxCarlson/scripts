# LLMD-65 messaging capability matrix

This matrix describes the current offline candidate. A successful `llmd send --apply` means only that the exact recipients were revalidated and the message was durably queued. It does not call a provider. A capability label in preview is a route requirement, not proof that the route is installed or usable in the current session.

| Provider | Eligible recipient | Existing-session route | Prepared-session route | Idle / turn behavior | Evidence and current result |
| --- | --- | --- | --- | --- | --- |
| Codex | Exact active managed session with complete runtime and terminal/process identity. | The adapter can use `turn/steer` for an exact active turn or `thread/inject_items` for no-turn append only when the caller supplies an authenticated owner handle already bound to the exact thread. LLMD does not discover that owner, start a competing server, or wire a production caller in this candidate. | No managed message hook is implemented. | `turn/start` is a separate explicit intent in the adapter and is not invoked by `llmd send`. | Guarded adapter receipts and rejection cases are offline-tested. No live app-server ownership or provider response was verified; operational route remains unavailable/queue-only. Preview code: `codex_app_server_owner_required`. |
| Antigravity (AGY) | Exact current managed slot resolved from `conversationId`, plus locally verified activation, runtime, terminal launch and process evidence. Ambiguous or incomplete identity fails closed. | No direct push to an idle existing session. | A standalone `PreInvocation` consumer can claim one queued message and emit `injectSteps` on a provider invocation, but only if Agent-Environment has separately prepared and activated the hook for that session. This branch does not install or activate it. | No idle push or extra turn. The message waits for a later invocation. | Guarded adapter/CLI tests verify exact identity, one atomic claim, bounded output and safe diagnostics. Emission is recorded `uncertain`; provider consumption is unconfirmed. Preview code: `agy_invocation_boundary_only`. |
| Claude Code | Exact active managed session is required before it can be selected; selection alone does not establish a transport. | No qualified targeted existing-session route is implemented. | No hook or Channel is enabled by this candidate. Channels require prior session enablement and authentication. | No turn is started. | Queue-only/unavailable; no Claude transport, session mutation or provider execution was tested. Preview code: `claude_channel_prerequisite`. |
| Unknown, unmanaged, inactive, stopped, ambiguous or incomplete identity | Excluded from eligible recipients with a reason. | None. | None. | None. | Never inferred from recency, labels or workspace paths; no retargeting. |

## Receipt semantics

- `queued` means durable LLMD enqueue only.
- A guarded test transport may record simulated `delivered` or `failed` outcomes; those do not qualify native provider behavior.
- An AGY `injectSteps` response is an invocation-boundary emission, not evidence that Antigravity consumed or processed the message. It remains `uncertain` and is not automatically retried.
- A timeout or other possible-send ambiguity remains `uncertain`; no automatic resend occurs.
- Recipient claims bind the exact slot activation, provider, environment, native session, process and terminal-launch identity. Workspace/cwd evidence is resolved from that referenced authoritative terminal-launch record.

## Separate operational gates

Agent-Environment owns hook preview, trust preparation, installation, activation, drift detection and rollback. An authorized AGY live qualification must separately verify the installed command, exact session, non-target isolation, invocation timing and actual provider consumption evidence. Codex owner discovery/attachment and Claude's selected exact-session route require independent design and qualification. No provider route should be described as operational until those receipts exist.
