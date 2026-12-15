import argparse
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from file_utils.io_throttle import ByteRateLimiter  # noqa: E402
from ps_mover import mover as m  # noqa: E402


def _make_tree(tmp_path: Path, files: dict[str, bytes]) -> tuple[Path, Path]:
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    for rel, data in files.items():
        p = src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        os.utime(p, (1_700_000_000, 1_700_000_000))
    return src, dst


def test_run_parser_accepts_write_and_read_limits():
    ap = m.build_parser()
    ns = ap.parse_args(["run", "-s", "src", "-d", "dst", "-O", "50", "-I", "100M"])
    assert ns.write_limit == 50 * m.MB
    assert ns.read_limit == 100 * m.MB

    ns2 = ap.parse_args(["run", "--write-limit", "500K/s", "--read-limit", "1.5GB"])
    assert ns2.write_limit == 500 * 1024
    assert ns2.read_limit == 1.5 * m.GB

    ns3 = ap.parse_args(["run", "-O", "0", "-I", "0"])
    assert ns3.write_limit is None and ns3.read_limit is None

    for bad in (["run", "-O", "-5"], ["run", "-I", "bogus"], ["analyze", "-O", "10"]):
        with pytest.raises(SystemExit) as exc:
            ap.parse_args(bad)
        assert exc.value.code == 2


def test_mover_throttles_copy_and_hash_reads(tmp_path, monkeypatch):
    payload = b"abcd" * (64 * 1024)  # 256 KiB (4 x 64 KiB chunks)
    src, dst = _make_tree(tmp_path, {"star1/clip.mp4": payload})
    now = [0.0]

    def fake_clock():
        return now[0]

    def fake_sleep(dt):
        now[0] += dt

    monkeypatch.setattr(
        m,
        "ByteRateLimiter",
        lambda rate: ByteRateLimiter(rate, burst_seconds=0.0, sleep_step=0.25, clock=fake_clock, sleep=fake_sleep),
    )

    rc = m.main(
        [
            "run",
            "-k",
            "manga",
            "-s",
            str(src),
            "-d",
            str(dst),
            "-w",
            str(tmp_path / "work"),
            "-u",
            "-c",
            "-F",
            "no-such-ffprobe",
            "-O",
            "64K",
            "-I",
            "128K",
        ],
        default_work=None,
    )
    assert rc == 0
    assert (dst / "star1" / "clip.mp4").read_bytes() == payload
    assert not (src / "star1").exists()
    # 256 KiB copied at 64 KiB/s (~3s across 4 chunks) + 2x256 KiB hashed at 128 KiB/s (~3.5s) -> >= 6s
    assert now[0] >= 6.0
    log_text = (tmp_path / "work" / "mover.log").read_text(encoding="utf-8")
    assert "speed limits: write 64.0 KB/s, read 0.1 MB/s" in log_text
    # Limits are per-run and not persisted into saved settings.
    assert "write_limit" not in m.load_settings(tmp_path / "work")
    assert "read_limit" not in m.load_settings(tmp_path / "work")


def test_mover_throttles_duplicate_compare_reads(tmp_path, monkeypatch):
    payload = b"same" * (64 * 1024)  # 256 KiB (4 x 64 KiB chunks)
    src, dst = _make_tree(tmp_path, {"star1/dup.mp4": payload})
    (dst / "star1").mkdir()
    (dst / "star1" / "dup.mp4").write_bytes(payload)

    now = [0.0]
    monkeypatch.setattr(
        m,
        "ByteRateLimiter",
        lambda rate: ByteRateLimiter(
            rate, burst_seconds=0.0, sleep_step=0.25, clock=lambda: now[0], sleep=lambda dt: now.__setitem__(0, now[0] + dt)
        ),
    )

    rc = m.main(
        [
            "run",
            "-k",
            "manga",
            "-s",
            str(src),
            "-d",
            str(dst),
            "-w",
            str(tmp_path / "work"),
            "-u",
            "-c",
            "-I",
            "128K",
        ],
        default_work=None,
    )
    assert rc == 0
    assert not (src / "star1").exists()
    # Both source and destination files (2 * 256 KiB = 512 KiB) are hashed across 8 chunks at 128 KiB/s -> >= 3.5s.
    assert now[0] >= 3.5


def test_dashboard_shows_limits_only_when_set(tmp_path):
    src, dst = _make_tree(tmp_path, {"a/f.bin": b"x"})
    base = dict(
        source=str(src),
        dest=str(dst),
        dry_run=False,
        no_ui=True,
        no_color=True,
        min_age_minutes=0,
        min_diff_seconds=1.5,
        min_diff_pct=2.0,
        work_dir=str(tmp_path / "w"),
        quarantine=None,
        ffprobe="x",
        depth=1,
        patterns=None,
        rescan=False,
        cmd="run",
        refresh=0.2,
        pause_folders=0,
        pause_files=0,
        workers=2,
        kind="manga",
    )
    mv_unlimited = m.Mover(argparse.Namespace(**base))
    rows_unlimited = ["".join(t for _, t in r) if isinstance(r, list) else r for r in mv_unlimited.dash_lines()]
    assert not any(isinstance(r, str) and r.startswith("limits ") for r in rows_unlimited)

    mv_limited = m.Mover(argparse.Namespace(**base, write_limit=50 * m.MB, read_limit=80 * m.MB))
    rows_limited = ["".join(t for _, t in r) if isinstance(r, list) else r for r in mv_limited.dash_lines()]
    limit_rows = [r for r in rows_limited if isinstance(r, str) and r.startswith("limits ")]
    assert len(limit_rows) == 1
    assert "50.0 MB/s" in limit_rows[0] and "80.0 MB/s" in limit_rows[0]


def test_live_hotkeys_update_write_and_read_limits(tmp_path):
    src, dst = _make_tree(tmp_path, {"a/f.bin": b"x"})
    (tmp_path / "w").mkdir()
    ns = argparse.Namespace(
        source=str(src),
        dest=str(dst),
        dry_run=False,
        no_ui=True,
        no_color=True,
        min_age_minutes=0,
        min_diff_seconds=1.5,
        min_diff_pct=2.0,
        work_dir=str(tmp_path / "w"),
        quarantine=None,
        ffprobe="x",
        depth=1,
        patterns=None,
        rescan=False,
        cmd="run",
        refresh=0.2,
        pause_folders=0,
        pause_files=0,
        workers=1,
        kind="manga",
    )
    mv = m.Mover(ns)
    assert mv.write_limit is None and mv.read_limit is None

    for ch in "o50M\r":
        mv.handle_key(ch)
    mv.drain_keys()
    assert mv.write_limit == 50 * m.MB
    assert mv.write_limiter.rate == 50 * m.MB

    for ch in "i250K\r":
        mv.handle_key(ch)
    mv.drain_keys()
    assert mv.read_limit == 250 * 1024
    assert mv.read_limiter.rate == 250 * 1024

    # Invalid input leaves existing cap intact
    for ch in "o99Z\r":
        mv.handle_key(ch)
    mv.drain_keys()
    assert mv.write_limit == 50 * m.MB

    # 0 resets cap to unlimited
    for ch in "o0\ri0\r":
        mv.handle_key(ch)
    mv.drain_keys()
    assert mv.write_limit is None and mv.write_limiter.rate is None
    assert mv.read_limit is None and mv.read_limiter.rate is None

    key_text = "".join(t for _, t in mv.key_bar())
    assert "[o] write cap" in key_text and "[i] read cap" in key_text
