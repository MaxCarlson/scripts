"""Durable, exact-recipient messaging inbox for managed LLMD sessions.

The inbox is stored separately from the dispatcher materialized registry so a
new messaging feature does not force older active dispatcher processes through
a registry schema upgrade. Dispatcher records remain authoritative for target
identity and liveness; this module stores immutable recipient snapshots and
transactional delivery state only.
"""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import json
import os
import sqlite3
import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

MAX_BODY_BYTES = 16 * 1024
MAX_TTL_SECONDS = 7 * 24 * 60 * 60
_STORE_SCHEMA_VERSION = 2
CLAIM_LEASE_SECONDS = 60
_DELIVERY_CANDIDATE_PAGE_SIZE = 64
SAFE_DELIVERY_DETAILS = frozenset(
    {
        "recipient_identity_changed_before_injection",
        "claim_expired_before_injection",
        "agy_provider_consumption_unconfirmed",
        "transport_result_uncertain",
        "provider_rejected_request",
        "provider_acknowledged",
        "claim_deadline_elapsed",
        "owner_process_unverifiable",
    }
)


class DeliveryStatus(StrEnum):
    """State of one immutable message-to-session delivery."""

    QUEUED = "queued"
    DELIVERING = "delivering"
    DELIVERED = "delivered"
    ACKNOWLEDGED = "acknowledged"
    FAILED = "failed"
    UNCERTAIN = "uncertain"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class TransportOutcome(StrEnum):
    """Evidence returned by one transport attempt."""

    DELIVERED = "delivered"
    ACKNOWLEDGED = "acknowledged"
    FAILED = "failed"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True, slots=True)
class RecipientSelection:
    """One explicit target mode for a message recipient snapshot."""

    gui: str | None = None
    agent: str | None = None
    all_running: bool = False

    def __post_init__(self) -> None:
        if self.all_running and (self.gui or self.agent):
            raise ValueError("Choose either a GUI/agent target or the all-running selection.")
        if self.agent and not self.gui:
            raise ValueError("An agent target requires GUI or all-running selection.")
        if not self.all_running and not self.gui:
            raise ValueError("Choose GUI or all-running selection.")


@dataclass(frozen=True, slots=True)
class RecipientResolution:
    recipients: tuple[RecipientSnapshot, ...]
    excluded: tuple[dict[str, str], ...]
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class RecipientSnapshot:
    """Exact LLMD identity captured when a message is queued."""

    gui_id: str
    gui_alias: str
    slot_id: str
    agent_name: str
    agent_number: int
    environment_id: str
    runtime_kind: str
    provider: str
    native_session_id: str
    terminal_session_id: str
    terminal_launch_id: str
    provider_process_pid: int
    provider_process_started_ns: int
    provider_process_precision_ns: int
    observed_at: str
    activation_id: str | None = None
    activation_sequence: int | None = None

    def __post_init__(self) -> None:
        required = (
            self.gui_id,
            self.gui_alias,
            self.slot_id,
            self.agent_name,
            self.environment_id,
            self.runtime_kind,
            self.provider,
            self.native_session_id,
            self.terminal_session_id,
            self.terminal_launch_id,
            self.observed_at,
        )
        if any(not isinstance(value, str) or not value.strip() for value in required):
            raise ValueError("A recipient snapshot requires complete GUI, slot, environment, runtime, provider, session, terminal, and observation identity.")
        if isinstance(self.agent_number, bool) or not isinstance(self.agent_number, int) or self.agent_number < 1:
            raise ValueError("A recipient snapshot requires a positive LLMD agent number.")
        if (self.activation_id is None) != (self.activation_sequence is None):
            raise ValueError("A recipient snapshot activation requires both ID and sequence evidence.")
        if self.activation_id is not None and (
            not isinstance(self.activation_id, str)
            or not self.activation_id.strip()
            or isinstance(self.activation_sequence, bool)
            or not isinstance(self.activation_sequence, int)
            or self.activation_sequence < 1
        ):
            raise ValueError("A recipient snapshot activation identity must be exact and positive.")
        if (
            isinstance(self.provider_process_pid, bool)
            or isinstance(self.provider_process_started_ns, bool)
            or isinstance(self.provider_process_precision_ns, bool)
            or not isinstance(self.provider_process_pid, int)
            or not isinstance(self.provider_process_started_ns, int)
            or not isinstance(self.provider_process_precision_ns, int)
            or self.provider_process_pid < 1
            or self.provider_process_started_ns < 1
            or self.provider_process_precision_ns < 0
        ):
            raise ValueError("A recipient snapshot requires exact provider process identity evidence.")

    def to_json(self) -> str:
        return json.dumps(
            {
                "gui_id": self.gui_id,
                "gui_alias": self.gui_alias,
                "slot_id": self.slot_id,
                "agent_name": self.agent_name,
                "agent_number": self.agent_number,
                "environment_id": self.environment_id,
                "runtime_kind": self.runtime_kind,
                "provider": self.provider,
                "native_session_id": self.native_session_id,
                "terminal_session_id": self.terminal_session_id,
                "terminal_launch_id": self.terminal_launch_id,
                "activation_id": self.activation_id,
                "activation_sequence": self.activation_sequence,
                "provider_process_pid": self.provider_process_pid,
                "provider_process_started_ns": self.provider_process_started_ns,
                "provider_process_precision_ns": self.provider_process_precision_ns,
                "observed_at": self.observed_at,
            },
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, value: str) -> RecipientSnapshot:
        data = json.loads(value)
        return cls(**data)


@dataclass(frozen=True, slots=True)
class MessageRecipient:
    recipient_id: str
    snapshot: RecipientSnapshot
    status: DeliveryStatus
    attempt_count: int
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class Message:
    message_id: str
    created_at: datetime
    expires_at: datetime
    content_sha256: str
    recipients: tuple[MessageRecipient, ...]
    body: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class DeliveryAttempt:
    attempt_id: str
    recipient_id: str
    outcome: TransportOutcome | None
    started_at: datetime
    claim_expires_at: datetime | None
    finished_at: datetime | None
    detail: str | None
    body: str | None = field(default=None, repr=False)
    recipient: RecipientSnapshot | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class QueuedDelivery:
    """One exact inbox item returned to a provider-boundary adapter."""

    message_id: str
    recipient_id: str
    snapshot: RecipientSnapshot
    expires_at: datetime
    claim_id: str
    claim_expires_at: datetime
    content_sha256: str
    body: str = field(repr=False)


def _as_utc(value: datetime | None) -> datetime:
    current = value or datetime.now(UTC)
    if current.tzinfo is None:
        raise ValueError("Messaging timestamps must include a timezone.")
    return current.astimezone(UTC)


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _process_start_token(pid: int) -> str | None:
    """Return a PID-reuse-resistant process start token where the OS exposes it."""
    if pid < 1:
        return None
    if os.name == "nt":
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetProcessTimes.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
        ]
        kernel32.GetProcessTimes.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            creation = wintypes.FILETIME()
            exit_time = wintypes.FILETIME()
            kernel_time = wintypes.FILETIME()
            user_time = wintypes.FILETIME()
            if not kernel32.GetProcessTimes(
                handle,
                ctypes.byref(creation),
                ctypes.byref(exit_time),
                ctypes.byref(kernel_time),
                ctypes.byref(user_time),
            ):
                return None
            if exit_time.dwHighDateTime or exit_time.dwLowDateTime:
                return None
            return str((creation.dwHighDateTime << 32) | creation.dwLowDateTime)
        finally:
            kernel32.CloseHandle(handle)
    stat_path = Path(f"/proc/{pid}/stat")
    try:
        value = stat_path.read_text(encoding="ascii")
        fields = value[value.rfind(")") + 2 :].split()
        return fields[19] if len(fields) > 19 else None
    except (OSError, UnicodeError):
        return None


def _current_owner_start_token() -> str:
    try:
        token = _process_start_token(os.getpid())
    except (OSError, AttributeError, ctypes.ArgumentError):
        token = None
    if token is None:
        raise RuntimeError("Delivery owner process identity is unavailable; no attempt was claimed.")
    return token


def _claim_owner_matches(row: sqlite3.Row) -> bool:
    """Confirm that this process still has the identity that created the claim."""
    pid = os.getpid()
    token = _process_start_token(pid)
    return token is not None and int(row["owner_pid"]) == pid and row["owner_start_token"] == token


def same_recipient_identity(left: RecipientSnapshot, right: RecipientSnapshot) -> bool:
    """Compare immutable destination evidence while ignoring capture timestamp only."""
    return (
        left.gui_id,
        left.gui_alias,
        left.slot_id,
        left.agent_name,
        left.agent_number,
        left.environment_id,
        left.runtime_kind,
        left.provider,
        left.native_session_id,
        left.terminal_session_id,
        left.terminal_launch_id,
        left.activation_id,
        left.activation_sequence,
        left.provider_process_pid,
        left.provider_process_started_ns,
        left.provider_process_precision_ns,
    ) == (
        right.gui_id,
        right.gui_alias,
        right.slot_id,
        right.agent_name,
        right.agent_number,
        right.environment_id,
        right.runtime_kind,
        right.provider,
        right.native_session_id,
        right.terminal_session_id,
        right.terminal_launch_id,
        right.activation_id,
        right.activation_sequence,
        right.provider_process_pid,
        right.provider_process_started_ns,
        right.provider_process_precision_ns,
    )


class MessageStore:
    """Cross-process durable queue with exclusive, no-retry delivery claims."""

    def __init__(self, home_dir: Path | str) -> None:
        self.home_dir = Path(home_dir).expanduser().resolve()
        self.database_path = self.home_dir / "messages.sqlite3"
        self.home_dir.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=15, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 15000")
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA synchronous = FULL")
        return connection

    @contextlib.contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    @contextlib.contextmanager
    def _reading(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._transaction() as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS messaging_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            current = connection.execute(
                "SELECT value FROM messaging_metadata WHERE key = 'schema_version'"
            ).fetchone()
            if current is not None and int(current[0]) not in {1, _STORE_SCHEMA_VERSION}:
                raise RuntimeError("Unsupported LLMD message inbox schema; preserve the inbox and upgrade LLMD.")
            connection.execute(
                """CREATE TABLE IF NOT EXISTS messages (
                    message_id TEXT PRIMARY KEY,
                    body TEXT NOT NULL,
                    content_sha256 TEXT NOT NULL,
                    recipient_fingerprint TEXT NOT NULL,
                    ttl_seconds INTEGER NOT NULL,
                    idempotency_key TEXT UNIQUE,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS message_recipients (
                    recipient_id TEXT PRIMARY KEY,
                    message_id TEXT NOT NULL REFERENCES messages(message_id) ON DELETE CASCADE,
                    snapshot_json TEXT NOT NULL,
                    slot_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    current_attempt_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS delivery_attempts (
                    attempt_id TEXT PRIMARY KEY,
                    recipient_id TEXT NOT NULL REFERENCES message_recipients(recipient_id) ON DELETE CASCADE,
                    outcome TEXT,
                    owner_pid INTEGER NOT NULL,
                    owner_start_token TEXT,
                    started_at TEXT NOT NULL,
                    claim_expires_at TEXT,
                    finished_at TEXT,
                    detail TEXT
                )"""
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_message_recipient_status ON message_recipients(status, message_id)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_delivery_attempt_recipient ON delivery_attempts(recipient_id, started_at)"
            )
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(delivery_attempts)")}
            if "claim_expires_at" not in columns:
                connection.execute("ALTER TABLE delivery_attempts ADD COLUMN claim_expires_at TEXT")
            connection.execute(
                "INSERT INTO messaging_metadata(key, value) VALUES ('schema_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(_STORE_SCHEMA_VERSION),),
            )

    @staticmethod
    def _validate_body(body: str) -> bytes:
        if not isinstance(body, str) or not body.strip():
            raise ValueError("Message content must not be empty.")
        try:
            content = body.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValueError("Message content must be valid UTF-8 text.") from exc
        if len(content) > MAX_BODY_BYTES:
            raise ValueError(f"Message content exceeds the {MAX_BODY_BYTES}-byte limit.")
        return content

    @staticmethod
    def _validate_ttl(ttl_seconds: int) -> int:
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or not 1 <= ttl_seconds <= MAX_TTL_SECONDS:
            raise ValueError(f"Message TTL must be from 1 to {MAX_TTL_SECONDS} seconds.")
        return ttl_seconds

    @staticmethod
    def _validate_idempotency_key(value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip() or len(value) > 128 or any(ord(ch) < 32 for ch in value):
            raise ValueError("Idempotency key must be 1-128 printable characters.")
        return value

    def enqueue(
        self,
        body: str,
        recipients: Sequence[RecipientSnapshot],
        *,
        ttl_seconds: int = 3600,
        idempotency_key: str | None = None,
        now: datetime | None = None,
    ) -> Message:
        content = self._validate_body(body)
        ttl = self._validate_ttl(ttl_seconds)
        dedupe_key = self._validate_idempotency_key(idempotency_key)
        unique: dict[tuple[str, str, str, str], RecipientSnapshot] = {}
        for recipient in recipients:
            if not isinstance(recipient, RecipientSnapshot):
                raise ValueError("Recipients must be exact LLMD identity snapshots.")
            if recipient.activation_id is None or recipient.activation_sequence is None:
                raise ValueError("Recipients require exact activation ID and sequence evidence.")
            key = (recipient.slot_id, recipient.provider, recipient.environment_id, recipient.native_session_id)
            if key in unique:
                raise ValueError("A message cannot contain the same exact session more than once.")
            unique[key] = recipient
        if not unique:
            raise ValueError("A message requires at least one verified recipient.")
        ordered = [unique[key] for key in sorted(unique)]
        snapshots = [recipient.to_json() for recipient in ordered]
        recipient_fingerprint = hashlib.sha256("\n".join(snapshots).encode("utf-8")).hexdigest()
        content_sha256 = hashlib.sha256(content).hexdigest()
        created = _as_utc(now)
        expires = created + timedelta(seconds=ttl)
        message_id = str(uuid.uuid4())

        with self._transaction() as connection:
            if dedupe_key:
                existing = connection.execute(
                    "SELECT message_id, content_sha256, recipient_fingerprint, ttl_seconds "
                    "FROM messages WHERE idempotency_key = ?",
                    (dedupe_key,),
                ).fetchone()
                if existing:
                    if (
                        existing["content_sha256"] != content_sha256
                        or existing["recipient_fingerprint"] != recipient_fingerprint
                        or existing["ttl_seconds"] != ttl
                    ):
                        raise ValueError("Idempotency key already identifies a different message request.")
                    return self._load_message(connection, existing["message_id"], include_body=True)

            connection.execute(
                """INSERT INTO messages
                   (message_id, body, content_sha256, recipient_fingerprint, ttl_seconds,
                    idempotency_key, created_at, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    message_id,
                    body,
                    content_sha256,
                    recipient_fingerprint,
                    ttl,
                    dedupe_key,
                    _timestamp(created),
                    _timestamp(expires),
                ),
            )
            for recipient, snapshot_json in zip(ordered, snapshots, strict=True):
                connection.execute(
                    """INSERT INTO message_recipients
                       (recipient_id, message_id, snapshot_json, slot_id, status, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        str(uuid.uuid4()),
                        message_id,
                        snapshot_json,
                        recipient.slot_id,
                        DeliveryStatus.QUEUED.value,
                        _timestamp(created),
                        _timestamp(created),
                    ),
                )
        return self.get_message(message_id)

    def _load_message(self, connection: sqlite3.Connection, message_id: str, *, include_body: bool) -> Message:
        row = connection.execute("SELECT * FROM messages WHERE message_id = ?", (message_id,)).fetchone()
        if row is None:
            raise KeyError("Message not found.")
        recipients = connection.execute(
            "SELECT * FROM message_recipients WHERE message_id = ? ORDER BY slot_id, recipient_id",
            (message_id,),
        ).fetchall()
        return Message(
            message_id=row["message_id"],
            created_at=_parse_timestamp(row["created_at"]),
            expires_at=_parse_timestamp(row["expires_at"]),
            content_sha256=row["content_sha256"],
            recipients=tuple(
                MessageRecipient(
                    recipient_id=recipient["recipient_id"],
                    snapshot=RecipientSnapshot.from_json(recipient["snapshot_json"]),
                    status=DeliveryStatus(recipient["status"]),
                    attempt_count=int(recipient["attempt_count"]),
                    updated_at=_parse_timestamp(recipient["updated_at"]),
                )
                for recipient in recipients
            ),
            body=row["body"] if include_body else None,
        )

    def get_message(self, message_id: str, *, include_body: bool = True) -> Message:
        with self._reading() as connection:
            return self._load_message(connection, message_id, include_body=include_body)

    def list_messages(self, *, limit: int = 100, include_body: bool = False) -> list[Message]:
        if not 1 <= limit <= 1000:
            raise ValueError("Message list limit must be from 1 to 1000.")
        current = _as_utc(None)
        with self._transaction() as connection:
            self._expire_due(connection, current)
            rows = connection.execute(
                "SELECT message_id FROM messages ORDER BY created_at DESC, message_id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [self._load_message(connection, row[0], include_body=include_body) for row in rows]

    @staticmethod
    def _expire_due(connection: sqlite3.Connection, current: datetime) -> None:
        connection.execute(
            """UPDATE message_recipients SET status = ?, updated_at = ?
               WHERE status = ? AND EXISTS (
                 SELECT 1 FROM messages m
                 WHERE m.message_id = message_recipients.message_id AND m.expires_at <= ?
               )""",
            (
                DeliveryStatus.EXPIRED.value,
                _timestamp(current),
                DeliveryStatus.QUEUED.value,
                _timestamp(current),
            ),
        )

    @staticmethod
    def _attempt_from_row(row: sqlite3.Row, *, body: str | None = None, recipient: RecipientSnapshot | None = None) -> DeliveryAttempt:
        return DeliveryAttempt(
            attempt_id=row["attempt_id"],
            recipient_id=row["recipient_id"],
            outcome=TransportOutcome(row["outcome"]) if row["outcome"] else None,
            started_at=_parse_timestamp(row["started_at"]),
            claim_expires_at=_parse_timestamp(row["claim_expires_at"]) if row["claim_expires_at"] else None,
            finished_at=_parse_timestamp(row["finished_at"]) if row["finished_at"] else None,
            detail=row["detail"],
            body=body,
            recipient=recipient,
        )

    def list_attempts(self, recipient_id: str) -> list[DeliveryAttempt]:
        with self._reading() as connection:
            rows = connection.execute(
                "SELECT * FROM delivery_attempts WHERE recipient_id = ? ORDER BY started_at, attempt_id",
                (recipient_id,),
            ).fetchall()
            return [self._attempt_from_row(row) for row in rows]

    def queued_deliveries_for_slot(
        self, recipient: RecipientSnapshot, *, now: datetime | None = None, limit: int = 1
    ) -> list[QueuedDelivery]:
        """Atomically claim queued items matching one full immutable recipient identity."""
        if not isinstance(recipient, RecipientSnapshot) or not recipient.activation_id:
            raise ValueError("An exact activation-bound recipient snapshot is required to claim queued delivery items.")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 32:
            raise ValueError("Queued delivery claim limit must be between 1 and 32.")
        current = _as_utc(now)
        owner_start_token = _current_owner_start_token()
        with self._transaction() as connection:
            self._expire_due(connection, current)
            deliveries: list[QueuedDelivery] = []
            after: tuple[str, str, str] | None = None
            while len(deliveries) < limit:
                after_clause = ""
                parameters: list[object] = [
                    recipient.slot_id,
                    DeliveryStatus.QUEUED.value,
                    _timestamp(current),
                ]
                if after is not None:
                    after_clause = "AND (m.created_at, m.message_id, r.recipient_id) > (?, ?, ?)"
                    parameters.extend(after)
                parameters.append(_DELIVERY_CANDIDATE_PAGE_SIZE)
                rows = connection.execute(
                    f"""SELECT r.message_id, r.recipient_id, r.snapshot_json, r.status, m.created_at,
                              m.expires_at, m.content_sha256, m.body
                       FROM message_recipients r JOIN messages m USING (message_id)
                       WHERE r.slot_id = ? AND r.status = ? AND m.expires_at > ? {after_clause}
                       ORDER BY m.created_at, m.message_id, r.recipient_id LIMIT ?""",
                    parameters,
                ).fetchall()
                if not rows:
                    break
                for row in rows:
                    after = (row["created_at"], row["message_id"], row["recipient_id"])
                    try:
                        saved = RecipientSnapshot.from_json(row["snapshot_json"])
                    except (KeyError, TypeError, ValueError):
                        continue
                    if not same_recipient_identity(saved, recipient):
                        continue
                    attempt = self._claim_row(connection, row, recipient, current, owner_start_token)
                    if attempt is None:
                        continue
                    deliveries.append(
                        QueuedDelivery(
                            message_id=row["message_id"],
                            recipient_id=row["recipient_id"],
                            snapshot=recipient,
                            expires_at=_parse_timestamp(row["expires_at"]),
                            claim_id=attempt.attempt_id,
                            claim_expires_at=min(
                                current + timedelta(seconds=CLAIM_LEASE_SECONDS),
                                _parse_timestamp(row["expires_at"]),
                            ),
                            content_sha256=row["content_sha256"],
                            body=row["body"],
                        )
                    )
                    if len(deliveries) >= limit:
                        break
            return deliveries

    def claim_recipient(
        self,
        message_id: str,
        recipient_id: str,
        *,
        expected_snapshot: RecipientSnapshot,
        now: datetime | None = None,
    ) -> DeliveryAttempt | None:
        claimed_at = _as_utc(now)
        if not isinstance(expected_snapshot, RecipientSnapshot) or not expected_snapshot.activation_id:
            raise ValueError("An exact activation-bound recipient snapshot is required to claim delivery.")
        owner_start_token = _current_owner_start_token()
        with self._transaction() as connection:
            row = connection.execute(
                """SELECT r.*, m.body, m.expires_at FROM message_recipients r
                   JOIN messages m USING (message_id)
                   WHERE r.message_id = ? AND r.recipient_id = ?""",
                (message_id, recipient_id),
            ).fetchone()
            if row is None or row["status"] != DeliveryStatus.QUEUED.value:
                return None
            if not same_recipient_identity(RecipientSnapshot.from_json(row["snapshot_json"]), expected_snapshot):
                return None
            if claimed_at >= _parse_timestamp(row["expires_at"]):
                connection.execute(
                    "UPDATE message_recipients SET status = ?, updated_at = ? WHERE recipient_id = ? AND status = ?",
                    (DeliveryStatus.EXPIRED.value, _timestamp(claimed_at), recipient_id, DeliveryStatus.QUEUED.value),
                )
                return None
            return self._claim_row(connection, row, expected_snapshot, claimed_at, owner_start_token)

    @staticmethod
    def _claim_row(
        connection: sqlite3.Connection,
        row: sqlite3.Row,
        expected_snapshot: RecipientSnapshot,
        claimed_at: datetime,
        owner_start_token: str,
    ) -> DeliveryAttempt | None:
        if row["status"] != DeliveryStatus.QUEUED.value:
            return None
        if not same_recipient_identity(RecipientSnapshot.from_json(row["snapshot_json"]), expected_snapshot):
            return None
        if claimed_at >= _parse_timestamp(row["expires_at"]):
            connection.execute(
                "UPDATE message_recipients SET status = ?, updated_at = ? WHERE recipient_id = ? AND status = ?",
                (DeliveryStatus.EXPIRED.value, _timestamp(claimed_at), row["recipient_id"], DeliveryStatus.QUEUED.value),
            )
            return None
        attempt_id = str(uuid.uuid4())
        claim_expires_at = min(
            claimed_at + timedelta(seconds=CLAIM_LEASE_SECONDS), _parse_timestamp(row["expires_at"])
        )
        connection.execute(
            """INSERT INTO delivery_attempts
               (attempt_id, recipient_id, outcome, owner_pid, owner_start_token, started_at, claim_expires_at)
               VALUES (?, ?, NULL, ?, ?, ?, ?)""",
            (attempt_id, row["recipient_id"], os.getpid(), owner_start_token, _timestamp(claimed_at), _timestamp(claim_expires_at)),
        )
        updated = connection.execute(
            """UPDATE message_recipients SET status = ?, attempt_count = attempt_count + 1,
               current_attempt_id = ?, updated_at = ?
               WHERE recipient_id = ? AND status = ?""",
            (DeliveryStatus.DELIVERING.value, attempt_id, _timestamp(claimed_at), row["recipient_id"], DeliveryStatus.QUEUED.value),
        )
        if updated.rowcount != 1:
            raise RuntimeError("Delivery claim lost its exclusive recipient update.")
        attempt = connection.execute("SELECT * FROM delivery_attempts WHERE attempt_id = ?", (attempt_id,)).fetchone()
        return MessageStore._attempt_from_row(
            attempt,
            body=row["body"],
            recipient=expected_snapshot,
        )

    def release_claim_before_injection(
        self, attempt_id: str, *, detail: str = "recipient identity changed before provider injection", now: datetime | None = None
    ) -> None:
        """Record a confirmed no-injection attempt and make that recipient claimable again."""
        released_at = _as_utc(now)
        with self._transaction() as connection:
            row = connection.execute(
                """SELECT a.*, r.status, r.current_attempt_id, m.body
                   FROM delivery_attempts a JOIN message_recipients r USING (recipient_id)
                   JOIN messages m USING (message_id) WHERE a.attempt_id = ?""",
                (attempt_id,),
            ).fetchone()
            if row is None:
                raise KeyError("Delivery attempt not found.")
            if not _claim_owner_matches(row):
                raise ValueError("Delivery claim owner identity mismatch.")
            if row["outcome"] is not None or row["status"] != DeliveryStatus.DELIVERING.value or row["current_attempt_id"] != attempt_id:
                raise ValueError("Delivery claim is stale or already finalized.")
            safe_detail = self._safe_detail(detail)
            connection.execute(
                "UPDATE delivery_attempts SET outcome = ?, finished_at = ?, detail = ? WHERE attempt_id = ? AND outcome IS NULL",
                (TransportOutcome.FAILED.value, _timestamp(released_at), safe_detail, attempt_id),
            )
            connection.execute(
                "UPDATE message_recipients SET status = ?, current_attempt_id = NULL, updated_at = ? "
                "WHERE recipient_id = ? AND current_attempt_id = ? AND status = ?",
                (DeliveryStatus.QUEUED.value, _timestamp(released_at), row["recipient_id"], attempt_id, DeliveryStatus.DELIVERING.value),
            )

    def finish_attempt(
        self,
        attempt_id: str,
        outcome: TransportOutcome,
        *,
        detail: str | None = None,
        acknowledgement_id: str | None = None,
        now: datetime | None = None,
    ) -> DeliveryAttempt:
        try:
            resolved_outcome = TransportOutcome(outcome)
        except ValueError as exc:
            raise ValueError("Unsupported transport outcome.") from exc
        if resolved_outcome is TransportOutcome.ACKNOWLEDGED and not acknowledgement_id:
            raise ValueError("Acknowledged delivery requires provider acknowledgement evidence.")
        finished = _as_utc(now)
        with self._transaction() as connection:
            row = connection.execute(
                """SELECT a.*, r.current_attempt_id, r.status, m.body
                   FROM delivery_attempts a JOIN message_recipients r USING (recipient_id)
                   JOIN messages m USING (message_id) WHERE a.attempt_id = ?""",
                (attempt_id,),
            ).fetchone()
            if row is None:
                raise KeyError("Delivery attempt not found.")
            if not _claim_owner_matches(row):
                raise ValueError("Delivery claim owner identity mismatch.")
            normal_completion = (
                row["outcome"] is None
                and row["status"] == DeliveryStatus.DELIVERING.value
                and row["current_attempt_id"] == attempt_id
            )
            late_completion = (
                row["outcome"] == TransportOutcome.UNCERTAIN.value
                and row["status"] == DeliveryStatus.UNCERTAIN.value
                and row["current_attempt_id"] == attempt_id
                and row["detail"] == "claim_deadline_elapsed"
                and resolved_outcome is not TransportOutcome.UNCERTAIN
                and int(row["owner_pid"]) == os.getpid()
                and _process_start_token(os.getpid()) == row["owner_start_token"]
            )
            if not normal_completion and not late_completion:
                raise ValueError("Delivery attempt is stale or already finalized.")
            safe_detail = self._safe_detail(detail)
            state = DeliveryStatus(resolved_outcome.value)
            if normal_completion:
                attempt_update = connection.execute(
                    "UPDATE delivery_attempts SET outcome = ?, finished_at = ?, detail = ? WHERE attempt_id = ? AND outcome IS NULL",
                    (resolved_outcome.value, _timestamp(finished), safe_detail, attempt_id),
                )
                recipient_update = connection.execute(
                    "UPDATE message_recipients SET status = ?, updated_at = ? WHERE current_attempt_id = ? AND status = ?",
                    (state.value, _timestamp(finished), attempt_id, DeliveryStatus.DELIVERING.value),
                )
            else:
                attempt_update = connection.execute(
                    "UPDATE delivery_attempts SET outcome = ?, finished_at = ?, detail = ? "
                    "WHERE attempt_id = ? AND outcome = ? AND detail = 'claim_deadline_elapsed'",
                    (resolved_outcome.value, _timestamp(finished), safe_detail, attempt_id, TransportOutcome.UNCERTAIN.value),
                )
                recipient_update = connection.execute(
                    "UPDATE message_recipients SET status = ?, updated_at = ? "
                    "WHERE current_attempt_id = ? AND status = ?",
                    (state.value, _timestamp(finished), attempt_id, DeliveryStatus.UNCERTAIN.value),
                )
            if attempt_update.rowcount != 1 or recipient_update.rowcount != 1:
                raise RuntimeError("Delivery attempt and recipient state changed during finalization.")
            final = connection.execute("SELECT * FROM delivery_attempts WHERE attempt_id = ?", (attempt_id,)).fetchone()
            return self._attempt_from_row(final)

    @staticmethod
    def _safe_detail(detail: str | None) -> str | None:
        if detail is None:
            return None
        # Do not normalize provider text and then attempt substring redaction:
        # whitespace and truncation make that check incomplete. Persist only
        # internal, bounded reason categories.
        return detail if isinstance(detail, str) and detail in SAFE_DELIVERY_DETAILS else "transport diagnostic omitted"

    def acknowledge_recipient(
        self, recipient_id: str, acknowledgement_id: str, *, now: datetime | None = None
    ) -> None:
        if not isinstance(acknowledgement_id, str) or not acknowledgement_id.strip():
            raise ValueError("Acknowledgement requires provider evidence.")
        current = _as_utc(now)
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT status, current_attempt_id FROM message_recipients WHERE recipient_id = ?",
                (recipient_id,),
            ).fetchone()
            if row is None:
                raise KeyError("Message recipient not found.")
            if row["status"] == DeliveryStatus.ACKNOWLEDGED.value:
                return
            if row["status"] != DeliveryStatus.DELIVERED.value or not row["current_attempt_id"]:
                raise ValueError("Only a delivered recipient can be acknowledged.")
            detail = self._safe_detail("provider_acknowledged")
            connection.execute(
                "UPDATE delivery_attempts SET outcome = ?, finished_at = ?, detail = ? WHERE attempt_id = ? AND outcome = ?",
                (
                    TransportOutcome.ACKNOWLEDGED.value,
                    _timestamp(current),
                    detail,
                    row["current_attempt_id"],
                    TransportOutcome.DELIVERED.value,
                ),
            )
            connection.execute(
                "UPDATE message_recipients SET status = ?, updated_at = ? WHERE recipient_id = ? AND status = ?",
                (
                    DeliveryStatus.ACKNOWLEDGED.value,
                    _timestamp(current),
                    recipient_id,
                    DeliveryStatus.DELIVERED.value,
                ),
            )

    def cancel_message(self, message_id: str, *, now: datetime | None = None) -> Message:
        cancelled_at = _as_utc(now)
        with self._transaction() as connection:
            exists = connection.execute("SELECT 1 FROM messages WHERE message_id = ?", (message_id,)).fetchone()
            if exists is None:
                raise KeyError("Message not found.")
            self._expire_due(connection, cancelled_at)
            connection.execute(
                """UPDATE message_recipients SET status = ?, updated_at = ?
                   WHERE message_id = ? AND status = ?""",
                (
                    DeliveryStatus.CANCELLED.value,
                    _timestamp(cancelled_at),
                    message_id,
                    DeliveryStatus.QUEUED.value,
                ),
            )
        return self.get_message(message_id)

    def recover_abandoned_claims(self, *, now: datetime | None = None) -> list[DeliveryAttempt]:
        """Bound in-flight claims by their lease without automatically retrying injection."""
        recovered_at = _as_utc(now)
        recovered: list[DeliveryAttempt] = []
        with self._transaction() as connection:
            rows = connection.execute(
                """SELECT a.*, r.status, r.current_attempt_id, m.body
                   FROM delivery_attempts a JOIN message_recipients r USING (recipient_id)
                   JOIN messages m USING (message_id)
                   WHERE r.status = ? AND a.outcome IS NULL""",
                (DeliveryStatus.DELIVERING.value,),
            ).fetchall()
            for row in rows:
                if row["current_attempt_id"] != row["attempt_id"]:
                    continue
                current_token = _process_start_token(int(row["owner_pid"]))
                owner_is_active = current_token is not None and current_token == row["owner_start_token"]
                lease_deadline = (
                    _parse_timestamp(row["claim_expires_at"])
                    if row["claim_expires_at"]
                    else _parse_timestamp(row["started_at"]) + timedelta(seconds=CLAIM_LEASE_SECONDS)
                )
                if owner_is_active and recovered_at < lease_deadline:
                    continue
                detail = "claim_deadline_elapsed" if owner_is_active else "owner_process_unverifiable"
                connection.execute(
                    "UPDATE delivery_attempts SET outcome = ?, finished_at = ?, detail = ? "
                    "WHERE attempt_id = ? AND outcome IS NULL",
                    (TransportOutcome.UNCERTAIN.value, _timestamp(recovered_at), detail, row["attempt_id"]),
                )
                connection.execute(
                    "UPDATE message_recipients SET status = ?, updated_at = ? "
                    "WHERE recipient_id = ? AND current_attempt_id = ? AND status = ?",
                    (
                        DeliveryStatus.UNCERTAIN.value,
                        _timestamp(recovered_at),
                        row["recipient_id"],
                        row["attempt_id"],
                        DeliveryStatus.DELIVERING.value,
                    ),
                )
                final = connection.execute(
                    "SELECT * FROM delivery_attempts WHERE attempt_id = ?", (row["attempt_id"],)
                ).fetchone()
                recovered.append(self._attempt_from_row(final))
        return recovered


def _observation_is_exact_running(observation: object | None) -> bool:
    if observation is None:
        return False
    from .runtime_discovery import EvidenceAvailability, MatchStatus, ProcessLiveness

    processes = getattr(observation, "processes", None)
    return (
        getattr(observation, "process_session_match", None) is MatchStatus.EXACT
        and getattr(observation, "process_liveness", None) is ProcessLiveness.RUNNING
        and getattr(observation, "process_availability", None) is EvidenceAvailability.COMPLETE
        and not bool(getattr(observation, "identity_conflict", True))
        and not bool(getattr(observation, "evidence_conflict", True))
        and isinstance(processes, tuple)
        and len(processes) == 1
        and getattr(processes[0], "identity", None) is not None
    )


def _slot_exclusion(slot: dict[str, object], reason: str) -> dict[str, str]:
    return {"slot_id": str(slot.get("slot_id") or ""), "agent_name": str(slot.get("name") or ""), "reason": reason}


def resolve_message_recipients(
    dispatcher: object,
    selection: RecipientSelection,
) -> RecipientResolution:
    """Resolve only active, exact, running sessions with one managed terminal receipt."""
    from .dispatcher import DispatcherService, _mutation_lock

    if not isinstance(dispatcher, DispatcherService):
        raise TypeError("Recipient resolution requires a DispatcherService.")
    with _mutation_lock(dispatcher.home_dir):
        return _resolve_message_recipients_locked(dispatcher, selection)


def _resolve_message_recipients_locked(
    dispatcher: object,
    selection: RecipientSelection,
) -> RecipientResolution:
    """Resolve a recipient roster from one serialized LLMD registry snapshot."""
    from .dispatcher import DispatcherService
    from .runtime_discovery import ManagementState

    if not isinstance(dispatcher, DispatcherService):
        raise TypeError("Recipient resolution requires a DispatcherService.")
    dispatcher._sync()
    if selection.all_running:
        gui_rows = dispatcher.list_guis(active_only=True)
    else:
        gui_rows = [dispatcher._gui(selection.gui or "", state_already_synced=True)]

    candidates: list[dict[str, object]] = []
    for gui_row in gui_rows:
        slots = dispatcher.list_slots(gui=str(gui_row["gui_id"]), active_only=False)
        if selection.agent:
            selected = selection.agent.strip()
            selected_number = selected[1:] if selected.startswith("#") else selected
            matches = [
                slot
                for slot in slots
                if str(slot["slot_id"]) == selected
                or str(slot["name"]).casefold() == selected.casefold()
                or str(slot.get("agent_number") or "") == selected_number
            ]
            if len(matches) != 1:
                raise ValueError("Agent selector did not resolve to exactly one slot in the selected GUI.")
            slots = matches
        candidates.extend({**slot, "gui_alias": gui_row["alias"]} for slot in slots)

    excluded: list[dict[str, str]] = []
    ready: list[dict[str, object]] = []
    requests: list[tuple[str, str, str]] = []
    for slot in candidates:
        if slot.get("state") != "active":
            excluded.append(_slot_exclusion(slot, "slot is inactive" if slot.get("state") == "inactive" else "slot is completed"))
            continue
        if slot.get("pending_launch_id"):
            excluded.append(_slot_exclusion(slot, "slot has a pending launch"))
            continue
        provider = str(slot.get("current_provider") or "")
        environment_id = str(slot.get("current_environment_id") or "")
        session_id = str(slot.get("current_session_id") or "")
        if not all((provider, environment_id, session_id)):
            excluded.append(_slot_exclusion(slot, "slot has no exact selected session"))
            continue
        key = (provider, environment_id, session_id)
        requests.append(key)
        ready.append(slot)

    counts: dict[tuple[str, str, str], int] = {}
    for slot in ready:
        key = (str(slot["current_provider"]), str(slot["current_environment_id"]), str(slot["current_session_id"]))
        counts[key] = counts.get(key, 0) + 1

    observations = dispatcher.observe_runtime_sessions(requests)
    environments = {item.environment_id: item for item in dispatcher.materializer.list_environments()}
    recipients: list[RecipientSnapshot] = []
    for slot in ready:
        provider = str(slot["current_provider"])
        environment_id = str(slot["current_environment_id"])
        session_id = str(slot["current_session_id"])
        key = (provider, environment_id, session_id)
        if counts[key] != 1:
            excluded.append(_slot_exclusion(slot, "native session is selected by multiple slots"))
            continue
        observation = observations.get(key)
        if not _observation_is_exact_running(observation):
            excluded.append(_slot_exclusion(slot, "runtime observation is unavailable or not exact and running"))
            continue
        if getattr(observation, "management", None) is ManagementState.CONFLICT:
            excluded.append(_slot_exclusion(slot, "managed-session evidence conflicts"))
            continue
        terminal = dispatcher.list_terminal_launches_for_session_identity(
            provider=provider, environment_id=environment_id, native_session_id=session_id
        )
        matching = [
            row for row in terminal
            if row.get("slot_id") == slot["slot_id"] and row.get("status") == "running"
            and row.get("terminal_session_id") and row.get("launch_id")
        ]
        if len(matching) != 1:
            excluded.append(_slot_exclusion(slot, "no exact running managed terminal launch"))
            continue
        environment = environments.get(environment_id)
        agent_number = slot.get("agent_number")
        if environment is None or not isinstance(agent_number, int) or agent_number < 1:
            excluded.append(_slot_exclusion(slot, "environment or authoritative agent number is unavailable"))
            continue
        row = matching[0]
        process_identity = observation.processes[0].identity
        authoritative_slot = dispatcher._slot_snapshot_ro(slot_id=str(slot["slot_id"]))
        activation = authoritative_slot.get("current") if authoritative_slot else None
        if not activation or (
            activation.get("provider"),
            activation.get("environment_id"),
            activation.get("native_session_id"),
        ) != (provider, environment_id, session_id):
            excluded.append(_slot_exclusion(slot, "authoritative activation identity is unavailable or changed"))
            continue
        activation_id = activation.get("activation_id")
        activation_sequence = activation.get("sequence")
        if (
            not isinstance(activation_id, str)
            or not activation_id.strip()
            or isinstance(activation_sequence, bool)
            or not isinstance(activation_sequence, int)
            or activation_sequence < 1
        ):
            excluded.append(_slot_exclusion(slot, "authoritative activation ID or sequence is unavailable"))
            continue
        recipients.append(
            RecipientSnapshot(
                gui_id=str(slot["gui_id"]),
                gui_alias=str(slot.get("gui_alias") or ""),
                slot_id=str(slot["slot_id"]),
                agent_name=str(slot["name"]),
                agent_number=agent_number,
                environment_id=environment_id,
                runtime_kind=str(environment.runtime_kind),
                provider=provider,
                native_session_id=session_id,
                terminal_session_id=str(row["terminal_session_id"]),
                terminal_launch_id=str(row["launch_id"]),
                provider_process_pid=process_identity.pid,
                provider_process_started_ns=process_identity.creation_time_ns,
                provider_process_precision_ns=process_identity.precision_ns,
                observed_at=observation.captured_at.astimezone(UTC).isoformat(timespec="microseconds"),
                activation_id=activation_id,
                activation_sequence=activation_sequence,
            )
        )
    recipients.sort(key=lambda recipient: (recipient.gui_id, recipient.agent_number, recipient.slot_id))
    captured = max(
        (observations.get((recipient.provider, recipient.environment_id, recipient.native_session_id)).captured_at
         for recipient in recipients),
        default=datetime.now(UTC),
    )
    return RecipientResolution(tuple(recipients), tuple(excluded), captured.astimezone(UTC))


def revalidate_message_recipient(dispatcher: object, recipient: RecipientSnapshot) -> None:
    """Fail closed unless an exact snapshot still names the current running managed session."""
    from .dispatcher import DispatcherService, _mutation_lock
    from .runtime_discovery import ManagementState

    if not isinstance(dispatcher, DispatcherService):
        raise TypeError("Recipient revalidation requires a DispatcherService.")
    with _mutation_lock(dispatcher.home_dir):
        dispatcher._sync()
        current = dispatcher._slot_snapshot_ro(slot_id=recipient.slot_id)
        if current is None or current.get("state") != "active" or current.get("gui_id") != recipient.gui_id:
            raise ValueError("Message recipient identity changed; delivery was not attempted.")
        if current.get("name") != recipient.agent_name or current.get("gui_alias") != recipient.gui_alias:
            raise ValueError("Message recipient GUI or agent identity changed; delivery was not attempted.")
        activation = current.get("current")
        if not activation or (
            activation.get("provider"),
            activation.get("environment_id"),
            activation.get("native_session_id"),
        ) != (recipient.provider, recipient.environment_id, recipient.native_session_id):
            raise ValueError("Message recipient identity changed; delivery was not attempted.")
        if (
            recipient.activation_id is None
            or recipient.activation_sequence is None
            or activation.get("activation_id") != recipient.activation_id
            or activation.get("sequence") != recipient.activation_sequence
        ):
            raise ValueError("Message recipient activation identity is missing or changed; delivery was not attempted.")
        if current.get("agent_number") != recipient.agent_number:
            raise ValueError("Message recipient identity changed; delivery was not attempted.")
        pending = dispatcher._row(
            "SELECT 1 FROM dispatcher_pending_launches WHERE slot_id = ? AND status = 'pending' LIMIT 1",
            (recipient.slot_id,),
        )
        if pending:
            raise ValueError("Message recipient has a pending session transition; delivery was not attempted.")
        launches = dispatcher.list_terminal_launches_for_session_identity(
            provider=recipient.provider,
            environment_id=recipient.environment_id,
            native_session_id=recipient.native_session_id,
        )
        exact_launches = [
            row for row in launches
            if row.get("slot_id") == recipient.slot_id
            and row.get("launch_id") == recipient.terminal_launch_id
            and row.get("terminal_session_id") == recipient.terminal_session_id
            and row.get("status") == "running"
        ]
        if len(exact_launches) != 1:
            raise ValueError("Message recipient managed terminal identity changed; delivery was not attempted.")
        environment = next(
            (item for item in dispatcher.materializer.list_environments() if item.environment_id == recipient.environment_id),
            None,
        )
        if environment is None or environment.runtime_kind != recipient.runtime_kind:
            raise ValueError("Message recipient runtime changed; delivery was not attempted.")
        observation = dispatcher.observe_runtime_session(
            recipient.provider, recipient.environment_id, recipient.native_session_id
        )
        if not _observation_is_exact_running(observation):
            raise ValueError("Message recipient runtime is not exactly observed as running; delivery was not attempted.")
        if getattr(observation, "management", None) is ManagementState.CONFLICT:
            raise ValueError("Message recipient managed-session evidence conflicts; delivery was not attempted.")
        process_identity = observation.processes[0].identity
        if (
            process_identity.pid,
            process_identity.creation_time_ns,
            process_identity.precision_ns,
        ) != (
            recipient.provider_process_pid,
            recipient.provider_process_started_ns,
            recipient.provider_process_precision_ns,
        ):
            raise ValueError("Message recipient provider process identity changed; delivery was not attempted.")
