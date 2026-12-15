import threading
import pytest

from file_utils import (
    ByteRateLimiter,
    calculate_file_hash,
    parse_byte_rate,
    throttled_chunk_size,
    throttled_copy_stream,
    throttled_read_chunks,
)


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def test_parse_byte_rate_units_and_unlimited():
    assert parse_byte_rate(None) is None
    assert parse_byte_rate("") is None
    assert parse_byte_rate("0") is None
    assert parse_byte_rate(0) is None
    assert parse_byte_rate("0M") is None
    assert parse_byte_rate("unlimited") is None
    assert parse_byte_rate("50") == 50 * 1024**2
    assert parse_byte_rate(25) == 25 * 1024**2
    assert parse_byte_rate("50", default_unit="B") == 50.0
    assert parse_byte_rate("500K") == 500 * 1024
    assert parse_byte_rate("500KB/s") == 500 * 1024
    assert parse_byte_rate("50MiB/s") == 50 * 1024**2
    assert parse_byte_rate("1.5G") == 1.5 * 1024**3
    assert parse_byte_rate("1024B") == 1024.0


@pytest.mark.parametrize("bad", ["-5", "-1M", "abc", "50Z", "10MB/h"])
def test_parse_byte_rate_rejects_invalid(bad):
    with pytest.raises(ValueError):
        parse_byte_rate(bad)


def test_throttled_chunk_size_scales_down_when_limited():
    assert throttled_chunk_size(16 * 1024 * 1024, None) == 16 * 1024 * 1024
    assert throttled_chunk_size(16 * 1024 * 1024, 0) == 16 * 1024 * 1024
    assert throttled_chunk_size(16 * 1024 * 1024, 100 * 1024**2) == 1024 * 1024
    assert throttled_chunk_size(16 * 1024 * 1024, 10 * 1024**2) == int(10 * 1024**2 * 0.05)
    assert throttled_chunk_size(16 * 1024 * 1024, 100 * 1024) == 64 * 1024


def test_byte_rate_limiter_pacing_and_idle_clamp():
    fc = _FakeClock(start=10.0)
    lim = ByteRateLimiter(1000.0, burst_seconds=0.2, sleep_step=0.1, clock=fc.clock, sleep=fc.sleep)

    # First 500 B fits immediately at t=10.0, advancing _next_free to 10.5.
    lim.acquire(500)
    assert fc.now == 10.0
    assert fc.sleeps == []

    # Next 500 B waits until 10.5, advancing _next_free to 11.0.
    lim.acquire(500)
    assert pytest.approx(fc.now) == 10.5
    assert sum(fc.sleeps) == pytest.approx(0.5)

    # Long idle gap (20s) clamps burst credit to burst_seconds (0.2s), not 20s.
    fc.now = 30.0
    lim.acquire(1000)  # needs 1.0s; starts from 29.8 -> waits until 29.8 (0s), next_free = 30.8
    assert fc.now == 30.0
    lim.acquire(500)
    assert pytest.approx(fc.now) == 30.8


def test_byte_rate_limiter_abort_and_shared_threads():
    fc = _FakeClock(start=0.0)
    lim = ByteRateLimiter(100.0, burst_seconds=0.0, sleep_step=0.05, clock=fc.clock, sleep=fc.sleep)
    lim.acquire(100)  # next_free = 1.0
    calls = 0

    def abort_after_two():
        nonlocal calls
        calls += 1
        if calls >= 3:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        lim.acquire(100, abort_check=abort_after_two)

    # Multi-thread reservations stay ordered without oversubscribing.
    real_fc = _FakeClock(start=0.0)
    lock = threading.Lock()

    def thread_sleep(sec: float) -> None:
        with lock:
            real_fc.now += sec

    shared = ByteRateLimiter(1000.0, burst_seconds=0.0, sleep_step=1.0, clock=lambda: real_fc.now, sleep=thread_sleep)
    results = []

    def worker():
        shared.acquire(500)
        with lock:
            results.append(real_fc.now)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 4
    assert max(results) >= 1.5


def test_throttled_copy_stream_and_hash(tmp_path):
    fc = _FakeClock(start=0.0)
    r_lim = ByteRateLimiter(2000.0, burst_seconds=0.0, sleep_step=0.5, clock=fc.clock, sleep=fc.sleep)
    w_lim = ByteRateLimiter(1000.0, burst_seconds=0.0, sleep_step=0.5, clock=fc.clock, sleep=fc.sleep)

    payload = b"hello world!" * 500  # 6000 bytes
    src = tmp_path / "src.bin"
    dst = tmp_path / "dst.bin"
    src.write_bytes(payload)

    chunks_seen = []
    with src.open("rb") as fi, dst.open("wb") as fo:
        copied = throttled_copy_stream(
            fi,
            fo,
            chunk_size=1024,
            read_limiter=r_lim,
            write_limiter=w_lim,
            on_chunk=lambda n, tot: chunks_seen.append((n, tot)),
        )
    assert copied == len(payload)
    assert dst.read_bytes() == payload
    assert chunks_seen[-1][1] == len(payload)
    # Write limiter (1000 B/s) dominates 6000 B copy -> ~5-6 seconds simulated.
    assert fc.now >= 5.0

    fc2 = _FakeClock(start=0.0)
    h_lim = ByteRateLimiter(1500.0, burst_seconds=0.0, sleep_step=0.5, clock=fc2.clock, sleep=fc2.sleep)
    digest = calculate_file_hash(src, block_size=1024, limiter=h_lim)
    assert digest == calculate_file_hash(dst)
    assert fc2.now >= 3.0

    with src.open("rb") as fi:
        all_bytes = b"".join(throttled_read_chunks(fi, chunk_size=2048))
    assert all_bytes == payload


def test_byte_rate_limiter_live_set_rate_wakes_sleeping_acquire():
    fc = _FakeClock(start=0.0)
    lim = ByteRateLimiter(10.0, burst_seconds=0.0, sleep_step=0.05, clock=fc.clock, sleep=fc.sleep)
    lim.acquire(100)  # _next_free = 10.0s

    orig_sleep = fc.sleep
    sleeps_seen = [0]

    def sleep_and_unlimit(dt):
        orig_sleep(dt)
        sleeps_seen[0] += 1
        if sleeps_seen[0] == 2:
            lim.set_rate(None)  # disable limit mid-wait

    lim._sleep = sleep_and_unlimit
    lim.acquire(10)  # would wait 10s, but exits right after set_rate(None)
    assert fc.now < 1.0
