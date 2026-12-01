# Notifications Module (`modules/notifications`)
<!-- version: 1.0.0 -->

Durable, provider-neutral notification broker and incident lifecycle management system for the `scripts` repository.

## Capabilities

- **Versioned Event Models (`EventEnvelopeV1`)**: Typed, validated notification envelopes with deterministic identity, strict timestamps, and opaque reference safety.
- **Durable SQLite Journal & Outbox**: ACID-compliant persistence using SQLite WAL mode, foreign keys, bounded busy timeouts, and automatic schema migrations.
- **Incident State Machine**: Complete tracking of `open`, `update`, `acknowledge`, `resolve`, and `reopen` states. Decouples operator acknowledgement from verified resolution.
- **Provider-Neutral Outbox**: Asynchronous delivery worker with exponential backoff, jitter, maximum retry limits, and dead-letter detection. Supports Telegram Bot API delivery (Phase 02) and `FakeProvider` for testing.
- **Secure Local Ingestion**: Python in-process publisher API and token-authenticated loopback HTTP service (`127.0.0.1:<port>`) with bounded timeouts ensuring zero blocking of safety-critical producers.
- **Telegram Android Delivery**: First-class Telegram Bot API adapter delivering alerts to Android over regular internet connectivity without VPN dependency. Enforces strict token redaction in URLs, traces, and error logs.
- **CLI (`scripts-notify`)**: Full-featured diagnostic and management interface supporting structured JSON output (`-j/--json`), file inputs (`-f/--file`), explicit mutation controls (`-a/--apply`), and Telegram enrollment commands.
- **Loopback host management (`scripts-notify-broker`)**: Preview-first status, health, direct start/stop, and reversible hidden Task Scheduler installation for the authenticated ingestion app.

## LLMD agent lifecycle notifications

The authenticated `POST /api/v1/agent-lifecycle` route accepts only the active LLMD slot identity, provider, bounded status, and timestamp. It renders a persistent per-slot Windows toast using group `llmd` and a deterministic tag; updates replace the prior entry and a `resumed` event removes only that slot's entry. Provider payloads and transcript text are rejected.

Set `LLMD_NOTIFICATION_SOUND=false` to silence lifecycle toasts or `LLMD_NOTIFICATION_SUPPRESS_BANNER=true` to add the entry without a desktop banner. Windows retention and user notification settings still apply. The helper uses AppUserModelID `MaxCarlson.LLMD.AgentNotifications`; interactive activation requires a Start Menu shortcut registered with the same ID and a running user-session helper.

## Command Line Usage

```bash
# Display general help
scripts-notify --help
scripts-notify-broker --help

# Preview Task Scheduler registration and removal
scripts-notify-broker install -j
scripts-notify-broker uninstall -j

# Inspect, start, stop, and health-check the loopback broker
scripts-notify-broker status -j
scripts-notify-broker start -j
scripts-notify-broker stop -j
scripts-notify-broker health -j

# Publish an event from JSON string or file
scripts-notify publish -j '{"schema_version": 1, "event_id": "...", ...}'
scripts-notify publish -f event.json

# List active incidents
scripts-notify incidents list -j

# Acknowledge an incident
scripts-notify incidents acknowledge -i <incident-id> -a

# Inspect outbox delivery status
scripts-notify outbox list -j

# Enroll and test Telegram bot delivery
scripts-notify telegram enroll -t <BOT_TOKEN> -c <CHAT_ID> -a
scripts-notify telegram status
scripts-notify telegram test -a

# Health check & diagnostics
scripts-notify health -j
```

The broker command is a new console entry point. The managed environment must perform the repository's full package refresh for this major version so the `scripts-notify-broker` wrapper is generated before task registration.
