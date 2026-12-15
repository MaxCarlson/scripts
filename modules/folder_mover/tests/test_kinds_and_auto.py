import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ps_mover import mover as m  # noqa: E402


def build(tmp):
    src, dst = tmp / "src", tmp / "dst"
    dst.mkdir()
    files = {
        "title1/01.jpg": b"a" * 100, "title1/02.webp": b"b" * 200,
        "set/title2/001.png": b"c" * 50, "set/title2/_mangadl/state.json": b"{}",
        "clash/01.jpg": b"new" * 10,
    }
    for rel, data in files.items():
        f = src / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
        os.utime(f, (1_700_000_000, 1_700_000_000))
    (dst / "clash").mkdir()
    (dst / "clash" / "01.jpg").write_bytes(b"different")
    return src, dst


def run(tmp, *extra):
    src, dst = build(tmp) if not (tmp / "src").exists() else (tmp / "src", tmp / "dst")
    return m.main(["run", "-k", "manga", "-s", str(src), "-d", str(dst), "-w", str(tmp / "work"), "-u", "-c",
                   "-F", "no-such-ffprobe", *extra], default_work=None), src, dst


def test_manga_moves_whole_titles_without_ffprobe(tmp_path):
    rc, src, dst = run(tmp_path)
    assert rc == 0
    assert (dst / "title1" / "01.jpg").read_bytes() == b"a" * 100
    assert (dst / "set" / "title2" / "_mangadl" / "state.json").exists()  # deep files and json come along
    assert not (src / "title1").exists() and not (src / "set").exists()   # finished folders are removed
    assert (src / "clash" / "01.jpg").exists() and (dst / "clash" / "01.jpg").read_bytes() == b"different"  # kept, reported
    assert (tmp_path / "work" / "skipped_files.csv").read_text().count("\n") >= 2


def test_default_work_dir_per_kind(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "WORK_HOME", tmp_path / "home")
    src, dst = build(tmp_path)
    assert m.main(["analyze", "-k", "manga", "-s", str(src), "-d", str(dst), "-c"]) == 0
    assert (tmp_path / "home" / "manga" / "mover.sqlite").exists()


def test_next_count_rules():
    assert m.next_count({1: 60}, 1, 4) == 2
    assert m.next_count({1: 60, 2: 90}, 2, 4) == 3
    assert m.next_count({1: 60, 2: 62}, 2, 4) is None
    assert m.next_count({2: 90, 3: 91}, 3, 4) is None
    assert m.next_count({2: 90, 3: 80}, 3, 4) == 1
    assert m.pick_count({1: 60, 2: 62}) == 1


def test_auto_box_renders(tmp_path):
    src, dst = build(tmp_path)
    ns = argparse.Namespace(source=str(src), dest=str(dst), dry_run=False, no_ui=True, no_color=True,
                            min_age_minutes=0, min_diff_seconds=1.5, min_diff_pct=2.0, work_dir=str(tmp_path / "w"),
                            quarantine=None, ffprobe="x", depth=1, patterns=None, rescan=False, cmd="run",
                            refresh=0.2, pause_folders=0, pause_files=0, workers=2, auto_workers=True, auto_max=4,
                            kind="manga")
    mv = m.Mover(ns)
    mv.auto.update(state="measure", n=3, res={2: 90e6}, t=100.0, b=9.6e9, settle=0.0, why="")
    rows = mv.auto_box()
    text = ["".join(t for _, t in r) for r in rows]
    assert len(text) == 5 and all(len(t) == len(text[0]) for t in text)
    assert "RUNNING" in text[0] and "2 workers" in text[1] and "3 workers" in text[2]
    mv.auto["why"] = "paused"
    assert "WAITING" in "".join(t for _, t in mv.auto_box()[0])
    mv.auto.update(state="settled", n=2, retest=m.time.monotonic() + 60)
    assert "SETTLED" in "".join(t for _, t in mv.auto_box()[0])


def test_custom_kind_and_larger_rule(tmp_path, monkeypatch):
    prof = tmp_path / "profiles"
    prof.mkdir()
    (prof / "docs.json").write_text('{"depth": 2, "patterns": ["*.pdf"], "conflict": "larger", "about": "pdfs"}')
    (prof / "bad.json").write_text('{"conflict": "nonsense"}')
    (prof / "_template.json").write_text('{"conflict": "newer"}')
    monkeypatch.setenv("PS_MOVER_PROFILES", str(tmp_path / "profiles"))
    monkeypatch.setattr(m, "KINDS", dict(m.KINDS))
    src, dst = tmp_path / "src", tmp_path / "dst"
    for root, name, size in ((src, "a/big.pdf", 500), (dst, "a/big.pdf", 100), (src, "a/small.pdf", 10),
                             (dst, "a/small.pdf", 90), (src, "a/same.pdf", 7), (src, "a/skip.txt", 5)):
        f = root / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x" * size if "same" not in name else b"1234567")
        os.utime(f, (1_700_000_000, 1_700_000_000))
    (dst / "a" / "same.pdf").write_bytes(b"1234567")
    assert m.main(["run", "-k", "docs", "-s", str(src), "-d", str(dst), "-w", str(tmp_path / "w"), "-u", "-c", "-a", "0"]) == 0
    assert "bad" not in m.KINDS and "_template" not in m.KINDS and m.KINDS["docs"]["conflict"] == "larger"
    assert (dst / "a" / "big.pdf").stat().st_size == 500          # larger source replaced it
    assert (dst / "a" / "small.pdf").stat().st_size == 90         # larger destination kept
    assert not (src / "a" / "small.pdf").exists()                 # ...and the source copy was quarantined
    assert (src / "a" / "skip.txt").exists()                      # not a *.pdf: untouched
    assert any((tmp_path / "dst_superseded").rglob("*.pdf"))


def test_kinds_add_change_remove(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PS_MOVER_PROFILES", str(tmp_path / "profiles"))
    assert m.main(["kinds", "-a", "comics", "-D", "0", "-e", "cbz,pdf", "-c", "newer", "-m", "comic files"]) == 0
    assert m.main(["kinds", "-a", "comics", "-c", "larger"]) == 0          # only the rule changes
    m.load_kinds()
    assert m.KINDS["comics"] == {"depth": 0, "patterns": ["*.cbz", "*.pdf"], "conflict": "larger", "about": "comic files"}
    assert m.main(["kinds", "-a", "manga", "-D", "3"]) == 0                # replace a built-in one
    m.load_kinds()
    assert m.KINDS["manga"]["depth"] == 3 and m.KINDS["manga"]["conflict"] == "keep"
    assert m.main(["kinds", "-r", "manga"]) == 0
    m.load_kinds()
    assert m.KINDS["manga"]["depth"] == 0                                  # built-in is back
    assert (tmp_path / "profiles" / "comics.json").is_file()              # one file per profile
    assert m.main(["kinds", "-r", "video"]) == 2                           # built-ins cannot be removed
    assert m.main(["kinds", "-a", "bad name!"]) == 2
    capsys.readouterr()
    assert m.main(["kinds"]) == 0
    out = capsys.readouterr().out
    assert "comics" in out and "yours" in out and "built in" in out


def test_shipped_template_is_a_valid_profile():
    import json
    t = json.loads((Path(m.PROFILES_DIR) / "_template.json").read_text(encoding="utf-8"))
    assert m.valid_kind(t) and "_help" in t
    m.load_kinds()  # the shipped folder loads without complaint and the template is not a kind
    assert "_template" not in m.KINDS and {"video", "manga"} <= set(m.KINDS)


def test_every_option_has_short_and_long_form():
    import argparse

    def walk(p, where):
        for a in p._actions:
            if isinstance(a, argparse._SubParsersAction):
                for name, sp in a.choices.items():
                    yield from walk(sp, f"{where} {name}")
            elif a.option_strings:
                yield where, a.option_strings

    bad = []
    for where, opts in walk(m.build_parser(), "psmover"):
        short = [o for o in opts if o.startswith("-") and not o.startswith("--")]
        long_ = [o for o in opts if o.startswith("--")]
        if not (short and long_) and opts != ["-h", "--help"]:
            bad.append((where, opts))
    assert not bad, bad


def test_version_and_entry_point():
    import pytest
    from ps_mover import cli
    with pytest.raises(SystemExit) as e:
        cli.main(["-V"])
    assert e.value.code == 0


def test_auto_table_and_worker_status(tmp_path):
    import argparse
    src, dst = build(tmp_path)
    ns = argparse.Namespace(source=str(src), dest=str(dst), dry_run=False, no_ui=True, no_color=True,
                            min_age_minutes=0, min_diff_seconds=1.5, min_diff_pct=2.0, work_dir=str(tmp_path / "w"),
                            quarantine=None, ffprobe="x", depth=1, patterns=None, rescan=False, cmd="run",
                            refresh=0.2, pause_folders=0, pause_files=0, workers=3, auto_workers=True, auto_max=4,
                            kind="video")
    mv = m.Mover(ns)
    mv.auto.update(state="measure", n=3, res={1: 44e6, 2: 92e6}, t=100.0, b=9.6e9, settle=0.0, why="",
                   hist={1: {"t": 930, "b": 41e9, "f": 9}, 2: {"t": 1800, "b": 170e9, "f": 30},
                         3: {"t": 100, "b": 9.6e9, "f": 2}})
    text = ["".join(t for _, t in r) for r in mv.auto_box()]
    assert len({len(t) for t in text}) == 1                      # every row exactly as wide as the border
    assert sum(t.lstrip("\u2502 ").startswith(d) for t in text for d in "123") == 3  # one line per tested count
    assert "best" in text[5 + 1] or any("best" in t for t in text)
    w = mv.workers[0]
    for label, word in (("a: x [source]", "HASHING SOURCE"), ("a: x [copy]", "HASHING COPY"), ("a.mp4", "COPYING"),
                        ("a: reading source to compare", "COMPARING"), ("a: reading video durations", "CHECKING LENGTH")):
        w.current = (label, 1, 2)
        assert mv.worker_status(w)[0] == word, label
    w.current = None
    assert mv.worker_status(w)[0] in ("PREPARING", "WAITING", "FINISHED")


def test_phase_speed_tracking(tmp_path):
    import argparse
    src, dst = build(tmp_path)
    ns = argparse.Namespace(source=str(src), dest=str(dst), dry_run=False, no_ui=True, no_color=True,
                            min_age_minutes=0, min_diff_seconds=1.5, min_diff_pct=2.0, work_dir=str(tmp_path / "w"),
                            quarantine=None, ffprobe="x", depth=1, patterns=None, rescan=False, cmd="run",
                            refresh=0.2, pause_folders=0, pause_files=0, workers=1, kind="manga")
    mv = m.Mover(ns)
    mv.phase_tot["copy"] = [600_000_000, 5.0]
    mv.phase_tot["readsrc"] = [1_200_000_000, 2.0]
    now = m.time.monotonic()
    mv.phase_recent["copy"].append((now, 100_000_000, 1.0))
    assert m.phase_of("a.mp4") == "copy" and m.phase_of("a [copy]") == "readcopy" and m.phase_of("a x durations") is None
    assert mv.phase_speed("copy")[1] == 120_000_000 and mv.phase_speed("readsrc")[1] == 600_000_000
    rows = ["".join(t for _, t in r) for r in mv.phase_rows()]
    assert "copy" in rows[0] and "read source" in rows[0] and "71%" in rows[1]


def test_work_folder_is_the_current_one_when_it_has_state(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "WORK_HOME", tmp_path / "home")
    src, dst = build(tmp_path)
    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(here)
    (here / "mover.sqlite").write_bytes(b"")  # marks it as a work folder
    assert m.main(["analyze", "-k", "manga", "-s", str(src), "-d", str(dst), "-c"]) == 0
    assert (here / "analysis.csv").exists() and not (tmp_path / "home").exists()


def test_panel_redraw_is_one_write_and_skips_identical_frames(monkeypatch):
    import io

    class Out(io.StringIO):
        writes = 0

        def isatty(self):
            return True

        def write(self, s):
            Out.writes += 1
            return super().write(s)
    out = Out()
    monkeypatch.setattr(m.sys, "stdout", out)
    monkeypatch.setattr(m, "enable_ansi_console", lambda: None)
    d = m.Dashboard(True, False)
    state = {"n": 1}
    d.render = lambda: [f"line {state['n']}", "second"]
    d.refresh()
    first = Out.writes
    assert first == 1                                   # the whole frame, in one write
    d.refresh()
    assert Out.writes == first                          # nothing changed: nothing written
    state["n"] = 2
    d.refresh()
    text = out.getvalue()
    assert Out.writes == first + 1 and "\x1b[2A" in text  # moves up over the old panel and draws over it
    assert "\x1b[2J" not in text and text.count("\x1b[J") == 2  # never erases the panel before drawing
    d.log("hello")
    assert Out.writes == first + 2 and "hello" in out.getvalue()
