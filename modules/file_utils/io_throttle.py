"""Reusable byte-rate limiting and throttled stream I/O helpers (standard library only)."""

from __future__ import annotations

import os
import re
import threading
import time
from typing import BinaryIO, Callable, Iterator

_UNIT_MULTIPLIERS: dict[str, int] = {
    "b": 1,
    "k": 1024,
    "kb": 1024,
    "kib": 1024,
    "m": 1024**2,
    "mb": 1024**2,
    "mib": 1024**2,
    "g": 1024**3,
    "gb": 1024**3,
    "gib": 1024**3,
    "t": 1024**4,
    "tb": 1024**4,
    "tib": 1024**4,
}

_RATE_RE = re.compile(r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*([a-zA-Z]*?)(?:/s)?\s*$")


def parse_byte_rate(
    raw: str | float | int | None,
    *,
    default_unit: str = "M",
) -> float | None:
    """Parse a byte-rate string into bytes/second, or ``None`` for unlimited.

    Accepted forms (case-insensitive, optional ``/s`` suffix):
    - ``None``, ``""``, ``"0"``, ``"unlimited"``, ``"none"`` -> ``None``
    - ``"50M"``, ``"50MB"``, ``"50MiB"``, ``"50MB/s"`` -> 50 MiB/s
    - ``"500K"``, ``"1.5G"``, ``"1024B"``
    - Bare numbers such as ``"50"`` or ``50`` use ``default_unit`` (``"M"`` by default,
      so ``"50"`` means 50 MiB/s).
    """
    if raw is None:
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        if raw < 0:
            raise ValueError(f"Rate must not be negative: {raw}")
        if raw == 0:
            return None
        unit_key = default_unit.strip().lower()
        if unit_key not in _UNIT_MULTIPLIERS:
            raise ValueError(f"Unknown default rate unit: {default_unit!r}")
        return float(raw) * _UNIT_MULTIPLIERS[unit_key]

    text = str(raw).strip()
    if not text:
        return None
    lowered = text.lower()
    if lowered in ("unlimited", "none", "off", "inf"):
        return None

    match = _RATE_RE.match(text)
    if not match:
        raise ValueError(
            f"Invalid rate {raw!r}; expected e.g. 50, 50M, 50MB/s, 500K, 1.5G, or 0 for unlimited"
        )
    num_str, unit_str = match.groups()
    value = float(num_str)
    if value < 0:
        raise ValueError(f"Rate must not be negative: {raw!r}")
    if value == 0:
        return None

    unit_key = (unit_str or default_unit).strip().lower()
    if unit_key not in _UNIT_MULTIPLIERS:
        raise ValueError(
            f"Unknown rate unit in {raw!r}; expected B, K, M, G, or T (optional B/iB and /s)"
        )
    return value * _UNIT_MULTIPLIERS[unit_key]


def throttled_chunk_size(
    default_chunk: int,
    bytes_per_sec: float | None,
    *,
    min_chunk: int = 64 * 1024,
    max_throttled_chunk: int = 1024 * 1024,
    slice_seconds: float = 0.05,
) -> int:
    """Return an I/O block size suited to ``bytes_per_sec``.

    When ``bytes_per_sec`` is unset or non-positive, returns ``default_chunk``.
    When throttled, caps blocks so writes/reads stay smooth instead of issuing
    multi-megabyte bursts followed by long sleeps.
    """
    if default_chunk <= 0:
        raise ValueError(f"default_chunk must be positive: {default_chunk}")
    if not bytes_per_sec or bytes_per_sec <= 0:
        return default_chunk
    target = int(bytes_per_sec * slice_seconds)
    bounded = max(min_chunk, target)
    return min(default_chunk, max_throttled_chunk, bounded)


class ByteRateLimiter:
    """Thread-safe virtual-clock (GCRA) byte rate limiter shared across workers."""

    def __init__(
        self,
        bytes_per_sec: float | None,
        *,
        burst_seconds: float = 0.2,
        sleep_step: float = 0.1,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if burst_seconds < 0:
            raise ValueError("burst_seconds must be non-negative")
        if sleep_step <= 0:
            raise ValueError("sleep_step must be positive")
        self._lock = threading.Lock()
        self._burst = float(burst_seconds)
        self._sleep_step = float(sleep_step)
        self._clock = clock
        self._sleep = sleep
        self._rate = self._normalize_rate(bytes_per_sec)
        self._next_free = self._clock()
        self._gen = 0

    @staticmethod
    def _normalize_rate(bytes_per_sec: float | None) -> float | None:
        if bytes_per_sec is None or bytes_per_sec <= 0:
            return None
        return float(bytes_per_sec)

    @property
    def rate(self) -> float | None:
        """Current limit in bytes/second, or ``None`` if unlimited."""
        with self._lock:
            return self._rate

    @rate.setter
    def rate(self, bytes_per_sec: float | None) -> None:
        self.set_rate(bytes_per_sec)

    def set_rate(self, bytes_per_sec: float | None) -> None:
        """Update the active rate limit in bytes/second (``None`` or ``<= 0`` disables)."""
        with self._lock:
            self._rate = self._normalize_rate(bytes_per_sec)
            self._next_free = self._clock()
            self._gen += 1

    def acquire(
        self,
        nbytes: int,
        *,
        abort_check: Callable[[], None] | None = None,
    ) -> None:
        """Wait until ``nbytes`` fit within the configured rate budget."""
        if nbytes <= 0:
            if abort_check:
                abort_check()
            return
        while True:
            with self._lock:
                rate = self._rate
                gen = self._gen
                if rate is None:
                    wait_until = None
                else:
                    now_t = self._clock()
                    earliest = now_t - self._burst
                    if self._next_free < earliest:
                        self._next_free = earliest
                    wait_until = self._next_free
                    self._next_free = wait_until + (nbytes / rate)
            if wait_until is None:
                if abort_check:
                    abort_check()
                return
            re_reserve = False
            while True:
                if abort_check:
                    abort_check()
                with self._lock:
                    if self._gen != gen:
                        if self._rate is None:
                            return
                        re_reserve = True
                        break
                remaining = wait_until - self._clock()
                if remaining <= 0:
                    return
                self._sleep(min(remaining, self._sleep_step))
            if not re_reserve:
                return


def _effective_rate(*limiters: ByteRateLimiter | None) -> float | None:
    rates = [lim.rate for lim in limiters if lim is not None and lim.rate]
    return min(rates) if rates else None


def throttled_read_chunks(
    file_obj: BinaryIO,
    *,
    chunk_size: int = 8 * 1024 * 1024,
    limiter: ByteRateLimiter | None = None,
    abort_check: Callable[[], None] | None = None,
) -> Iterator[bytes]:
    """Yield chunks from ``file_obj`` while honoring ``limiter`` and ``abort_check``."""
    while True:
        if abort_check:
            abort_check()
        read_size = throttled_chunk_size(chunk_size, limiter.rate if limiter else None)
        block = file_obj.read(read_size)
        if not block:
            break
        if limiter is not None:
            limiter.acquire(len(block), abort_check=abort_check)
        yield block


def throttled_copy_stream(
    src_file: BinaryIO,
    dst_file: BinaryIO,
    *,
    chunk_size: int = 16 * 1024 * 1024,
    read_limiter: ByteRateLimiter | None = None,
    write_limiter: ByteRateLimiter | None = None,
    on_chunk: Callable[[int, int], None] | None = None,
    fsync_every: int | Callable[[], int | None] | None = None,
    abort_check: Callable[[], None] | None = None,
) -> int:
    """Copy bytes from ``src_file`` to ``dst_file`` with optional read/write rate limits.

    Returns total bytes copied during this call.
    """
    copied = 0
    since_sync = 0
    while True:
        if abort_check:
            abort_check()
        block_size = throttled_chunk_size(chunk_size, _effective_rate(read_limiter, write_limiter))
        buf = src_file.read(block_size)
        if not buf:
            break
        n = len(buf)
        if read_limiter is not None:
            read_limiter.acquire(n, abort_check=abort_check)
        if write_limiter is not None:
            write_limiter.acquire(n, abort_check=abort_check)
        dst_file.write(buf)
        copied += n
        since_sync += n
        sync_threshold = fsync_every() if callable(fsync_every) else fsync_every
        if sync_threshold and since_sync >= sync_threshold:
            dst_file.flush()
            os.fsync(dst_file.fileno())
            since_sync = 0
        if on_chunk is not None:
            on_chunk(n, copied)
    return copied
