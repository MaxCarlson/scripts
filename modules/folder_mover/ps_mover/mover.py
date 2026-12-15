#!/usr/bin/env python3
"""
psmover: resumable, verified move of files from one drive to another, folder by folder.

For every folder under SOURCE (e.g. D:\\Pictures\\Saved\\tmpvids\\stars), files are moved to
DEST/<same folder>/<same sub-path>, one file at a time. If DEST has no such folder it is created.

Search depth (--depth, default 1)
- 1 = only files directly inside each folder:  stars\\xyz\\file.mp4
- 2 = also one level down:                     stars\\xyz\\sub\\file.mp4
- 0 = no limit.
Files found deeper keep their full sub-path on DEST, e.g. stars\\folder1\\subfolder\\file.xyz
becomes B:\\stars\\folder1\\subfolder\\file.xyz. Files outside the depth are never touched.

File filter (-P, default "*" = every file)
- Glob patterns for file names, separated by |, e.g. -P "*.mkv|*.mp4". Case-insensitive.
- --ext mp4 --ext mkv is shorthand for -P "*.mp4|*.mkv".
- Only matching files are moved; others stay on the source.

Initial analysis
- The first run scans every folder, one at a time, in processing order: file counts and sizes
  for every file type, within the search depth. Results are saved to:
    analysis.csv   (folder, file_type, files, bytes, search_depth; TOTAL rows per type)
    mover.sqlite   (the same scan, file by file, used for planning)
  Later runs reuse the saved scan. It is redone with --rescan, or automatically when the
  search depth is larger than the saved one. -P does not need a rescan.
- "analyze" prints the scan and writes the analysis file, and moves nothing.

Guarantees
- Copies go to "<name>.mover-partial" and are resumed byte-for-byte after an interruption.
  Before the source is deleted the copy is SHA-256 verified against it, then renamed into place.
- Progress is recorded in SQLite (one row per folder and file, plus all-time totals). Decisions
  are re-derived from the disk on every run, so stopping at any point (Ctrl+C, closed window,
  crash, power loss) is safe: run the same command again.
- A single-instance lock stops two runs working on the same tree.

Work folder (default: the folder this script is in): mover.sqlite, mover.log (real runs),
dry-run.log (dry runs), analysis.csv, skipped_files.csv, mover.lock

Console: a live panel shows the folder being worked on and its last five files, updated in
place. Every line, including each file's full result, goes to the log file. -u prints every
line to the console instead of the panel.

Name conflicts (same relative path already exists on DEST)
- Identical content (same size and SHA-256): the SOURCE copy is removed.
- Both are videos (ffprobe durations; unreadable durations, e.g. truncated files -> SKIPPED):
    * source longer, or the same length within -t (default 1.5 s), and the source is not
      smaller than the destination (within -p, default 2 %) -> REPLACES the destination; the
      old destination file goes to the quarantine folder.
    * destination longer, or the same length, and the destination is not smaller -> the
      destination is kept and the source copy goes to the quarantine folder.
    * anything else (e.g. longer but smaller) -> SKIPPED, both kept, reported.
- Non-video files whose contents differ -> SKIPPED, both kept, reported.

Commands
  psmover analyze -s "D:\\...\\tmpvids\\stars" -d "B:\\stars" [-D 2]
  psmover run     -s "D:\\...\\tmpvids\\stars" -d "B:\\stars" -P "*.mkv|*.mp4" [-D 1] [-n]
  psmover status
  Each command has its own help: psmover run -h
  Every option has a short and a long form, e.g. -s / --source.
"""

import argparse
import csv
import fnmatch
import hashlib
import json
import msvcrt
import os
import queue
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import unicodedata
from collections import deque
from datetime import datetime
from pathlib import Path

from file_utils.io_throttle import (
    ByteRateLimiter,
    parse_byte_rate,
    throttled_copy_stream,
    throttled_read_chunks,
)

VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".avi", ".mov", ".m4v", ".wmv", ".ts", ".m2ts",
              ".flv", ".mpg", ".mpeg", ".vob"}
IN_PROGRESS_RE = re.compile(r"(\.part|\.ytdl|\.tmp|\.crdownload|-frag\d+)$")  # yt-dlp partials and fragments
PARTIAL_SUFFIX = ".mover-partial"
TRANSFER_STATUSES = ("moved", "replaced", "superseded")  # these count as "files moved"
CHUNK = 16 * 1024 * 1024
FSYNC_EVERY = 256 * 1024 * 1024
HASH_CHUNK = 8 * 1024 * 1024
FLUSH_EVERY = 10.0   # seconds between saving running-time totals to the database
RATE_EVERY = 10.0    # seconds between average-speed recalculations
PANEL_FILE_LINES = 5  # how many recent files the live panel shows before older ones scroll off
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # never pop a console window
WORK_HOME = Path.home() / ".ps_mover"  # default work folders: ~/.ps_mover/<kind>
# A "kind" is a profile for one sort of collection: both sides have the same folder structure, each top-level
# folder is moved as a unit, and the same relative path may already exist on the destination.
#   depth     folder levels searched below each top folder (0 = no limit)
#   patterns  default file types (glob list), or None for every file
#   conflict  what to do when the same path exists on both sides with different contents
#             (identical contents always just remove the source copy):
#               duration  videos: longer wins, via ffprobe (other files are kept on both sides)
#               larger    the bigger file wins, the other goes to the quarantine folder
#               newer     the more recently modified file wins, the other goes to the quarantine folder
#               keep      keep both and list the file in skipped_files.csv
# More kinds are profile files in ps_mover/profiles/ (see _template.json there, or run: psmover kinds -h).
CONFLICT_RULES = ("duration", "larger", "newer", "keep")
KINDS = {
    "video": {"depth": 1, "patterns": None, "conflict": "duration",
              "about": "videos in <root>/<star>/; a name conflict is decided by video length"},
    "manga": {"depth": 0, "patterns": None, "conflict": "keep",
              "about": "manga/manhwa as <root>/<title>/<pages>, or <root>/<set>/<title>/<pages>. Moves every file "
                       "at any depth so a title stays whole; conflicting files are kept on both sides"},
}


BUILTIN_KINDS = {k: dict(v) for k, v in KINDS.items()}
USER_KINDS = set()  # kinds that come from a profile file and differ from the built-in one
PROFILES_DIR = Path(__file__).resolve().parent / "profiles"  # one <name>.json per profile; _template.json is the example
try:
    from . import __version__
except ImportError:  # run as a plain script file
    __version__ = "0.2.0"
PROFILE_KEYS = ("depth", "patterns", "conflict", "about")


def profiles_dir(path=None):
    return Path(path or os.environ.get("PS_MOVER_PROFILES") or PROFILES_DIR)


def valid_kind(k):
    return (isinstance(k, dict) and k.get("conflict", "keep") in CONFLICT_RULES
            and isinstance(k.get("depth", 1), int) and not isinstance(k.get("depth", 1), bool) and k.get("depth", 1) >= 0
            and (k.get("patterns") is None or (isinstance(k.get("patterns"), list)
                                               and all(isinstance(x, str) for x in k["patterns"]))))


def load_kinds(path=None):
    """Load every <name>.json in the profiles folder (names starting with _ are skipped). Missing keys take the
    defaults (depth 1, every file, keep both); a profile with a built-in name replaces the built-in one.
    Bad files are ignored with a note on stderr."""
    folder = profiles_dir(path)
    KINDS.clear()
    KINDS.update({k: dict(v) for k, v in BUILTIN_KINDS.items()})
    USER_KINDS.clear()
    for f in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        name = f.stem
        if name.startswith("_"):
            continue
        try:
            k = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            print(f"psmover: could not read {f}: {e}", file=sys.stderr)
            continue
        if not valid_kind(k):
            print(f"psmover: profile {f} is not valid (conflict is one of {', '.join(CONFLICT_RULES)}, "
                  f"depth a number, patterns a list or null); ignored", file=sys.stderr)
            continue
        kind = {"depth": k.get("depth", 1), "patterns": k.get("patterns"),
                "conflict": k.get("conflict", "keep"), "about": k.get("about", "your profile " + f.name)}
        KINDS[name] = kind
        if kind != BUILTIN_KINDS.get(name):
            USER_KINDS.add(name)


def show_kinds(path=None):
    print(f"{'kind':<10}{'depth':<7}{'conflict':<10}{'from':<9}file types / about")
    for name, k in sorted(KINDS.items()):
        src = "yours" if name in USER_KINDS else "built in"
        types = " ".join(k["patterns"]) if k["patterns"] else "every file"
        print(f"{name:<10}{(k['depth'] or 'any'):<7}{k['conflict']:<10}{src:<9}{types}  ({k['about']})")
    print(f"\nconflict rules: duration = longer video wins; larger = bigger file wins; newer = newer file wins; "
          f"keep = keep both, list it in skipped_files.csv\nprofiles are files in {profiles_dir(path)} "
          f"(see _template.json there)")


def edit_kinds(args):
    """psmover kinds --add/--remove: write or delete a profile file. Returns an exit code."""
    folder = profiles_dir(args.profiles_dir)
    if args.remove:
        f = folder / f"{args.remove}.json"
        if not f.is_file():
            print(f"psmover: there is no profile file for '{args.remove}' in {folder}"
                  + (" (built-in kinds are part of the program; make a profile with the same name to replace one)"
                     if args.remove in BUILTIN_KINDS else ""), file=sys.stderr)
            return 2
        f.unlink()
        msg = f"removed profile '{args.remove}'" + (" (the built-in one is back)" if args.remove in BUILTIN_KINDS else "")
    else:
        name = args.add
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", name):
            print("psmover: a kind name is 1 to 32 letters, digits, - or _ (not starting with _ or -)", file=sys.stderr)
            return 2
        base = dict(KINDS.get(name) or {"depth": 1, "patterns": None, "conflict": "keep"})  # start from the current one
        if args.depth is not None:
            base["depth"] = args.depth
        if args.types is not None:
            base["patterns"] = None if args.types.strip() in ("", "*") else \
                [x.strip() if any(c in x for c in "*?[") else f"*.{x.strip().lstrip('.')}"
                 for x in re.split(r"[|,]", args.types) if x.strip()]
        if args.conflict:
            base["conflict"] = args.conflict
        if args.about:
            base["about"] = args.about
        base.setdefault("about", "defined by you")
        if not valid_kind(base):
            print("psmover: that kind is not valid", file=sys.stderr)
            return 2
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}.json").write_text(
            json.dumps({k: base[k] for k in PROFILE_KEYS}, indent=2) + "\n", encoding="utf-8")
        msg = f"saved profile '{name}': depth {base['depth'] or 'any'}, " \
              f"{' '.join(base['patterns']) if base['patterns'] else 'every file'}, conflict {base['conflict']}"
    print(msg + f"\nprofiles folder: {folder}")
    return 0


def best_count(res):
    """Worker count with the highest measured speed (the fewer workers win a tie)."""
    return max(res, key=lambda k: (res[k], -k)) if res else None


def next_count(res, n, mx):
    """Which worker count the auto-tuner tries after n, given the speeds measured so far; None = settle."""
    best = best_count(res)
    if best is None:
        return None
    if (n == best and n + 1 <= mx and (n + 1) not in res
            and (n == min(res) or res[n] >= res.get(n - 1, 0) * AUTO_GAIN)):
        return n + 1  # still improving upward: try one more
    if best > 1 and (best - 1) not in res and n >= best:
        return best - 1  # nothing better above: is one fewer just as fast?
    return None


def pick_count(res):
    """The fewest workers within 5% of the fastest speed."""
    top = max(res.values())
    return min(k for k in res if res[k] >= top * 0.95)


TB, GB, MB = 1024 ** 4, 1024 ** 3, 1024 ** 2

RESET, BOLD, DIM = "\x1b[0m", "\x1b[1m", "\x1b[2m"
RED, GREEN, YELLOW, BLUE, MAGENTA, CYAN = "\x1b[31m", "\x1b[32m", "\x1b[33m", "\x1b[34m", "\x1b[35m", "\x1b[36m"


def color_for(msg):
    """ANSI colour for a console line, chosen by what it reports. '' = no colour."""
    if "ERROR" in msg:
        return RED
    if ": REPLACE -" in msg:
        return YELLOW
    if ": SUPERSEDED -" in msg:
        return MAGENTA
    if ": DUP_REMOVE -" in msg:
        return CYAN
    if ": SKIP -" in msg:
        return RED if "REVIEW" in msg else YELLOW
    if ": MOVE -" in msg:
        return GREEN
    if ": DEFERRED -" in msg:
        return DIM
    if "COMPLETE - source folder removed" in msg:
        return GREEN + BOLD
    if "left on source" in msg:
        return YELLOW
    if "NEW FOLDER" in msg:
        return CYAN
    if "=== " in msg:
        return BOLD + BLUE
    if "analysis saved" in msg.lower():
        return GREEN
    if "resuming" in msg:
        return BLUE
    if "Inventory" in msg or msg.lstrip().startswith("To move") or "Not matching" in msg:
        return BOLD
    return ""

SCHEMA = """
CREATE TABLE IF NOT EXISTS folders (
    name TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    remaining INTEGER
);
CREATE TABLE IF NOT EXISTS files (
    folder TEXT NOT NULL,
    relpath TEXT NOT NULL,
    status TEXT NOT NULL,
    src_size INTEGER,
    dest_path TEXT,
    reason TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT,
    PRIMARY KEY (folder, relpath)
);
CREATE TABLE IF NOT EXISTS stats (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    total_seconds REAL NOT NULL DEFAULT 0,
    total_files INTEGER NOT NULL DEFAULT 0,
    total_bytes INTEGER NOT NULL DEFAULT 0
);
INSERT OR IGNORE INTO stats (id) VALUES (1);
CREATE TABLE IF NOT EXISTS scan_files (
    folder TEXT NOT NULL,
    relpath TEXT NOT NULL,
    ext TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    depth INTEGER NOT NULL,
    PRIMARY KEY (folder, relpath)
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def lp(path):
    """Long-path-safe string on Windows (paths over 240 chars)."""
    s = os.path.abspath(str(path))
    if os.name == "nt" and len(s) > 240 and not s.startswith("\\\\?\\"):
        return "\\\\?\\" + s
    return s


def now():
    return datetime.now().isoformat(timespec="seconds")


def fmt_hms(seconds):
    s = int(seconds)
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    return f"{d}d {h:02d}:{m:02d}:{s:02d}" if d else f"{h:02d}:{m:02d}:{s:02d}"


def fmt_size(n):
    if n >= TB:
        return f"{n / TB:.2f} TB"
    if n >= GB:
        return f"{n / GB:.2f} GB"
    if 0 < n < MB / 10:  # tiny files (fragments) would all show as 0.0 MB
        return f"{n / 1024:.1f} KB"
    return f"{n / MB:.1f} MB"


def fmt_rate(r):
    if r is None:
        return "calculating..."
    if r >= GB:
        return f"{r / GB:.2f} GB/s"
    if 0 < r < MB / 10:
        return f"{r / 1024:.1f} KB/s"
    return f"{r / MB:.1f} MB/s"


def parse_rate_arg(value):
    """Argparse type for -O/--write-limit and -I/--read-limit."""
    try:
        return parse_byte_rate(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def ext_of(filename):
    """Lowercase extension with the dot, or '(none)' for names without one."""
    return os.path.splitext(filename)[1].lower() or "(none)"


def build_patterns(pattern_values, ext_values):
    """-P '*.mkv|*.mp4' and --ext mp4 -> list of lowercase glob patterns, or None for all files."""
    out = []
    for v in pattern_values or []:
        out += [p.strip().lower() for p in v.replace(",", "|").split("|") if p.strip()]
    for v in ext_values or []:
        for e in v.split(","):
            e = e.strip().lower().lstrip(".")
            if e:
                out.append(f"*.{e}")
    return out or None


def iter_files(root, max_depth):
    """Yield (path, depth, name) for files up to max_depth folder levels below root.
    Depth 1 = files directly inside root. max_depth 0 = no limit."""
    stack = [(str(root), 1)]
    while stack:
        folder, level = stack.pop()
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name)
        except OSError:
            continue
        subdirs = []
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False):
                    subdirs.append((e.path, level + 1))
                elif e.is_file(follow_symlinks=False):
                    yield e.path, level, e.name
            except OSError:
                continue
        if max_depth == 0 or level < max_depth:
            stack.extend(subdirs)


def depth_of(relpath):
    return relpath.count("/") + 1


def enable_ansi_console():
    """Let Windows consoles interpret ANSI cursor codes used by the live dashboard."""
    if os.name != "nt":
        return
    import ctypes
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
    mode = ctypes.c_uint32()
    if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
        kernel32.SetConsoleMode(handle, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING


def file_hash(path, on_block=None, limiter=None, abort_check=None):
    """SHA-256 of a file. on_block(bytes_read_so_far) is called after each block."""
    h = hashlib.sha256()
    done = 0
    with open(lp(path), "rb") as f:
        for block in throttled_read_chunks(
            f,
            chunk_size=HASH_CHUNK,
            limiter=limiter,
            abort_check=abort_check,
        ):
            h.update(block)
            done += len(block)
            if on_block:
                on_block(done)
    return h.hexdigest()


def move_into_place(src, dst):
    os.makedirs(lp(Path(dst).parent), exist_ok=True)
    os.replace(lp(src), lp(dst))


def char_width(c):
    """Terminal columns for one character (CJK and full-width forms take two)."""
    return 2 if unicodedata.east_asian_width(c) in ("W", "F") else 1


def disp_width(s):
    return sum(char_width(c) for c in s)


def trunc(s, width):
    out, w = [], 0
    for c in s:
        cw = char_width(c)
        if w + cw > width:
            break
        out.append(c)
        w += cw
    return "".join(out)


def fit(s, width):
    """Cut or pad to exactly `width` columns, so box borders line up."""
    s = trunc(s, width)
    return s + " " * (width - disp_width(s))


RULE = "__rule__"  # a divider line inside the panel box


def as_segments(row):
    """A panel row is plain text, or a list of (colour, text) pieces."""
    return [("", row)] if isinstance(row, str) else row


def fit_segments(segs, width):
    """Cut or pad coloured pieces to exactly `width` columns."""
    out, w = [], 0
    for code, text in segs:
        if w >= width:
            break
        t = trunc(text, width - w)
        if t:
            out.append((code, t))
            w += disp_width(t)
    if w < width:
        out.append(("", " " * (width - w)))
    return out


def bar(frac, width=20):
    """A progress bar, e.g. ████░░░░ for 50% at width 8."""
    frac = min(1.0, max(0.0, frac))
    filled = round(frac * width)
    return "█" * filled + "░" * (width - filled)


class Dashboard:
    """Live panel at the bottom of the console. Lines printed with log() scroll above it.
    Drawn only on a terminal; otherwise lines are printed as they come."""

    def __init__(self, enabled, color):
        self.enabled = enabled and sys.stdout.isatty()
        self.color = color
        self.frame: tuple[str, str] | None = None  # (title, colour) when the panel is drawn inside a box
        self.lock = threading.RLock()  # re-entrant: a Ctrl+C message may arrive while drawing
        self.drawn = 0
        self._last = None  # the lines of the last frame, to skip identical redraws
        self.render = lambda: []
        if self.enabled:
            enable_ansi_console()

    def _width(self):
        return shutil.get_terminal_size((120, 25)).columns - 1

    def _erase(self):
        if self.drawn:
            sys.stdout.write(f"\x1b[{self.drawn}A\x1b[J")
            self.drawn = 0
            self._last = None

    def _paint(self, code, text):
        return f"{code}{text}{RESET}" if code and self.color else text

    def _build(self):
        """The panel as a list of finished lines (colours included)."""
        width = self._width()
        rows = self.render()  # render() also sets self.frame
        out = []
        if self.frame:
            title, frame = self.frame
            head = f"┌─ {title} "
            head += "─" * max(0, width - disp_width(head) - 1) + "┐"
            inner = width - 4
            body = []
            for row in rows:
                if row == RULE:
                    body.append(self._paint(frame, "├" + "─" * (width - 2) + "┤"))
                    continue
                segs = fit_segments(as_segments(row), inner)
                body.append(self._paint(frame, "│ ") + "".join(self._paint(c, t) for c, t in segs)
                            + self._paint(frame, " │"))
            # a panel taller than the window would scroll the console: keep the whole box on screen
            room = shutil.get_terminal_size((120, 25)).lines - 3
            out.append(self._paint(frame, trunc(head, width)))
            out += body[:max(room, 0)]
            out.append(self._paint(frame, "└" + "─" * (width - 2) + "┘"))
        else:
            for row in rows:
                if row != RULE:
                    out.append("".join(self._paint(c, t) for c, t in as_segments(row)))
        return out

    def _emit(self, out, message=None):
        """Put the panel on screen in ONE write, drawn over the old one instead of erasing it first: nothing
        blank is ever shown between frames. A message (a log line) is printed at the panel's old top row and
        the panel is drawn below it. Each line ends with erase-to-end-of-line so shorter text leaves no
        leftovers; whatever is left of an older, taller panel is cleared at the end. Synchronized output
        (\x1b[?2026) makes terminals that support it show the whole frame at once."""
        buf = ["\x1b[?2026h\x1b[?25l"]
        if self.drawn:
            buf.append(f"\x1b[{self.drawn}A")
        if message is not None:
            buf.append(message + "\x1b[K\n")
        buf.append("".join(line + "\x1b[K\n" for line in out))
        buf.append("\x1b[J\x1b[?25h\x1b[?2026l")
        sys.stdout.write("".join(buf))
        sys.stdout.flush()
        self.drawn = len(out)
        self._last = out

    def _draw(self):
        if self.enabled:
            self._emit(self._build())

    def log(self, msg, code=""):
        with self.lock:
            if not self.enabled:
                print(self._paint(code, msg), flush=True)
                return
            self._emit(self._build(), self._paint(code, trunc(msg, self._width())))

    def refresh(self):
        if not self.enabled:
            return
        with self.lock:
            out = self._build()
            if out != self._last:  # nothing changed since the last frame: leave the screen alone
                self._emit(out)

    def stop(self):
        """Draw the panel one last time and leave it on screen; later lines print below it."""
        with self.lock:
            if self.enabled:
                self._emit(self._build())
                self.drawn = 0  # nothing will erase this final box
                self.enabled = False


MAX_WORKERS = 8
_UNSET = object()
# the steps of moving a file, as the panel names them; phase_of() maps a progress label to one of these
PHASES = {"copy": "copy", "readcopy": "read copy", "readsrc": "read source", "compare": "compare"}
PHASE_RECENT = 60.0   # seconds of history behind the "now" speed of each step
AUTO_WINDOW = 240.0   # seconds of clean measuring per worker count (-A)
AUTO_SETTLE = 30.0    # seconds ignored after the count changes, while copies ramp up
AUTO_GAIN = 1.10      # one more worker must be this much faster to be kept
AUTO_RETEST = 2700.0  # seconds after settling before the choice is tested again


class Worker:
    """What one worker thread is doing: its folder, its file lines, the file it copies and its speed.
    Worker 0 is the main thread; with -W 1 it is the only one."""

    def __init__(self, n, lines):
        self.n = n
        self.thread = None
        self.idle = True
        self.current = None            # (label, done_bytes, size) of the file being copied
        self.inflight_bytes = 0        # bytes of that file copied so far
        self.now_label = None          # what the rolling "right now" speed is measuring
        self.now_samples = deque()     # (monotonic time, bytes done) within the last NOW_WINDOW seconds
        self.win_folder = None         # (word, name, index, total)
        self.win_lines: deque[tuple[str, str]] = deque(maxlen=lines)  # (colour or "sep", text)
        self.folder_plan = 0          # planned bytes of the folder being worked on
        self.folder_base = 0           # its bytes handled before this session
        self.folder_handled = 0        # its bytes handled this session
        self.files_seen = 0            # files this worker has looked at


def _per_worker(name):
    """Mover attribute that is really the calling thread's own Worker field."""
    return property(lambda self: getattr(self.me(), name),
                    lambda self, value: setattr(self.me(), name, value))


class Mover:
    current = _per_worker("current")
    inflight_bytes = _per_worker("inflight_bytes")
    now_label = _per_worker("now_label")
    now_samples = _per_worker("now_samples")
    win_folder = _per_worker("win_folder")
    win_lines = _per_worker("win_lines")
    folder_plan = _per_worker("folder_plan")
    folder_base = _per_worker("folder_base")
    folder_handled = _per_worker("folder_handled")

    def me(self):
        """The Worker of the calling thread (worker 0 for the main thread and the ticker)."""
        return getattr(self.tl, "w", None) or self.workers[0]

    def __init__(self, args):
        self.tl = threading.local()
        self.workers = [Worker(0, PANEL_FILE_LINES)]
        self.cnt_lock = threading.RLock()   # counters shared by the workers
        self.db_lock = threading.RLock()    # one database connection, used by one thread at a time
        self.pool_lock = threading.Lock()
        self.pool_ready = False
        self.folder_q = queue.Queue()
        self.abort = False                  # Ctrl+C or Q: every worker stops at its next chunk
        self.thread_stop = None             # what ended a worker thread early (Q, or q)
        self.pause_mu = threading.Lock()
        self.pause_epoch = 0
        self.target_workers = max(1, min(MAX_WORKERS, getattr(args, "workers", 1) or 1))
        # speed of each step of the job: bytes and seconds, for the session and for the last PHASE_RECENT seconds
        self.phase_tot = {k: [0, 0.0] for k in PHASES}
        self.phase_recent = {k: deque() for k in PHASES}
        self.auto = None  # worker auto-tuning state (-A), see tune()
        if getattr(args, "auto_workers", False):
            self.auto = {"max": max(1, min(MAX_WORKERS, getattr(args, "auto_max", 4) or 4)), "state": "start"}
        self.pending_workers = None
        w_lim = getattr(args, "write_limit", None)
        r_lim = getattr(args, "read_limit", None)
        self.write_limit = float(w_lim) if w_lim and w_lim > 0 else None
        self.read_limit = float(r_lim) if r_lim and r_lim > 0 else None
        self.write_limiter = ByteRateLimiter(self.write_limit)
        self.read_limiter = ByteRateLimiter(self.read_limit)
        self.src = Path(args.source)
        self.dst = Path(args.dest)
        self.dry = args.dry_run
        self.min_age = args.min_age_minutes * 60
        self.min_secs = args.min_diff_seconds
        self.min_pct = args.min_diff_pct
        self.ffprobe = args.ffprobe
        self.work = Path(args.work_dir)
        self.kind = getattr(args, "kind", None) or "video"
        self.quarantine = (Path(args.quarantine) if args.quarantine
                           else self.dst.parent / f"{self.dst.name}_superseded")
        self.logfile = self.work / ("dry-run.log" if self.dry else "mover.log")
        self.db = None
        self.counts = {}
        self.max_depth = args.depth           # 0 = no limit
        self.patterns = args.patterns         # None = every file
        self.types = getattr(args, "ext", None)  # the file types given with -e, saved so a resume can reuse them
        self.rescan = args.rescan
        self.analyze_only = args.cmd == "analyze"
        self.from_saved = getattr(args, "from_saved", [])  # options taken from the last analyze/run
        self.pause_folders = getattr(args, "pause_folders", 0) or 0  # pause after every N folders (0 = never)
        self.pause_files = getattr(args, "pause_files", 0) or 0      # pause after every N files (0 = never)
        self.files_seen = 0
        if self.dry:
            STOP_NOTE[0] = "nothing was changed"
        elif self.analyze_only:
            STOP_NOTE[0] = "nothing was moved; the analysis is saved only when its scan finishes"
        else:
            STOP_NOTE[0] = "progress is saved after each file"
        self.color = (not getattr(args, "no_color", False)) and sys.stdout.isatty() and "NO_COLOR" not in os.environ
        if self.color:
            enable_ansi_console()
        self.analysis_note = "fresh scan"
        self.dry_bytes = 0
        self.type_totals = {}
        self.scan_files_total = 0
        self.scan_bytes_total = 0
        self.total_folders = 0
        self.left_folders = []

        # plan from the initial scan (matching files only, folders in this run)
        self.plan_files = 0
        self.plan_bytes = 0
        self.plan_folders = 0
        self.unselected = 0

        # all-time totals loaded from the database; session values live in memory
        self.stats_lock = threading.Lock()
        self.base_seconds = 0.0
        self.base_files = 0
        self.base_bytes = 0
        self.session_start = time.monotonic()
        self.last_flush = self.session_start
        self.last_rate = self.session_start
        self.session_files = 0
        self.session_bytes = 0
        self.inflight_bytes = 0  # bytes of the file being copied so far; counted in the totals while it copies
        self.now_label = None    # what the rolling "right now" speed is measuring
        self.now_samples = deque()  # (monotonic time, bytes done) within the last NOW_WINDOW seconds
        self.session_rate = None
        self.total_rate = None

        # what the dashboard shows
        self.current = None  # (label, done_bytes, size) of the file being copied
        self.folders_total = 0
        self.folders_done = 0
        self.folders_worked = 0  # folders where at least one file was looked at; the -b pause counts these
        self.errors = 0
        self.skipped = 0

        # live panel: the folder being worked on and the last few files in it, updated in place
        self.win_folder = None          # (word, name, index, total)
        lines_arg = getattr(args, "lines", None)
        self.lines_auto = lines_arg is None  # auto: the Folder section fills the console; -L N or l N sets a count
        self.file_lines = lines_arg or PANEL_FILE_LINES  # recent-file lines in the panel (auto adjusts it)
        self.types_limit = getattr(args, "types", 10)                  # file types listed on screen (0 = all)
        self.win_lines = deque(maxlen=self.file_lines)  # (colour or "sep", text); each worker has its own
        self.scan_counts = None         # (folders done, folders, files, bytes) during the analysis
        self.scanning = False
        self.refresh_every = getattr(args, "refresh", 0.2)
        self.phase = ""  # what the run is doing right now, shown in the box title
        self.dash = Dashboard(enabled=not args.no_ui, color=self.color)
        self.dash.render = self.dash_lines
        self.panel = self.dash.enabled
        ANNOUNCE[0] = lambda text: self.dash.log(text)
        self._stop = threading.Event()

        # hotkeys (only with a live console panel). Keys are read by a thread and applied by drain_keys(),
        # which runs on the ticker, during copies and during pauses.
        self.keys_live = bool(self.panel) and sys.stdin.isatty()
        self.key_q = queue.Queue()
        self.keys_lock = threading.Lock()
        self.keys_stop = threading.Event()
        self.entry = None             # (\"b\" or \"B\", digits typed so far) while a new limit is being entered
        self.paused = False
        self.pause_request = False    # p: pause at the next file boundary
        self.resume_request = False   # Enter or p while paused
        self.quit_after_file = False  # q
        self.quit_now = False         # Q
        self.pending_lines = None     # l: new number of recent-file lines, applied outside the key lock
        self.pending_workers = None   # w: new number of workers, applied outside the key lock
        self.pending_write_limit = _UNSET  # o: new write cap in bytes/s, applied outside the key lock
        self.pending_read_limit = _UNSET   # i: new read cap in bytes/s, applied outside the key lock
        self.plan_folder_bytes = {}   # planned bytes per folder, from the analysis (stored in meta 'plan')
        self.handled_base = 0         # bytes handled by earlier runs of this plan (from the database)
        self.session_handled = 0      # bytes handled this session (moved, replaced, quarantined, removed, skipped)
        self.folder_plan = 0          # planned bytes of the folder being worked on
        self.folder_base = 0          # its bytes handled before this session
        self.folder_handled = 0       # its bytes handled this session
        self.overall = None           # file counts across all runs, from the database (None until read)

    # ----- logging and state ------------------------------------------------

    def log(self, msg, code=None, console=True):
        """Append one line to the log file, and print it unless it is a per-file line that only
        the live panel shows (console=False while the panel is on)."""
        line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
        if code is None:
            code = color_for(msg) if self.color else ""
        if self.logfile:
            with open(self.logfile, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        if console or not self.panel:
            self.dash.log(line, code)

    def event(self, msg, short=None, code=None):
        """One file or folder happening. The full line always goes to the log file. With the live
        panel on, the console shows `short` in a rolling window of the last few files; otherwise
        the full line is printed."""
        if code is None:
            code = color_for(msg)
        if not (self.panel and short):
            self.log(msg, code)
            return
        self.log(msg, code, console=False)
        with self.dash.lock:
            self.win_lines.append((code, short))
        self.dash.refresh()

    def end_panel(self):
        """Take the live panel away for good; later lines print as plain text."""
        self.dash.stop()
        self.panel = False

    def pause(self, what):
        """Pause the run until Enter (or p) is pressed, or a quit key. Every finished file is already saved."""
        epoch = self.pause_epoch
        with self.pause_mu:  # one worker holds the pause; the others wait here at their next file or folder
            if self.pause_epoch != epoch:
                return  # another worker paused and resumed while this one waited: do not pause twice
            saved = self.phase
            more = "; other workers stop after the file they are on" if self.target_workers > 1 else ""
            self.phase = (f"PAUSED after {what}: press Enter (or p) to CONTINUE, q quits after this file, "
                          f"Q quits now{more}")
            self.paused = True
            self.log(f"Paused after {what}. Press Enter (or p) to continue; q quits after this file; "
                     f"Q quits now{more}.")
            if self.keys_live:
                with self.keys_lock:
                    self.resume_request = False
                while True:
                    self.drain_keys()  # keys (including changing the limits) still work while paused
                    with self.keys_lock:
                        if self.resume_request or self.quit_after_file or self.quit_now or self.abort:
                            self.resume_request = False
                            break
                    time.sleep(0.1)
            else:
                self.dash.refresh()
                try:
                    input()
                except EOFError:
                    self.log("No keyboard input available; continuing")
            self.paused = False
            self.phase = saved
            self.pause_epoch += 1
            self.log(f"Resumed after {what}." if not self.quit_after_file else f"Quit requested after {what}.")

    def boundary(self, what):
        """Between files and folders: honour a pause (p, or the every-N limits, which is what `what` says),
        then any quit request."""
        with self.keys_lock:
            ask = self.pause_request
            self.pause_request = False
        if what or ask:
            self.pause(what or "your request (p)")
        elif self.paused:
            with self.pause_mu:  # another worker holds a pause: wait until it is over
                pass
        with self.keys_lock:
            now, after = self.quit_now, self.quit_after_file
        if now or self.abort:
            raise KeyboardInterrupt
        if after:
            raise StopRequested()

    def drain_keys(self):
        """Apply every queued keypress. Messages are logged after the lock is released (lock order)."""
        while True:
            try:
                k = self.key_q.get_nowait()
            except queue.Empty:
                break
            self.handle_key(k)
        with self.keys_lock:
            n, self.pending_lines = self.pending_lines, None
            w, self.pending_workers = self.pending_workers, None
            wl, self.pending_write_limit = self.pending_write_limit, _UNSET
            rl, self.pending_read_limit = self.pending_read_limit, _UNSET
        if n is not None:
            self.set_window_lines(n)
        if w is not None:
            self.set_workers(w, manual=True)
        if wl is not _UNSET:
            self.set_write_limit(wl)
        if rl is not _UNSET:
            self.set_read_limit(rl)

    def set_write_limit(self, rate):
        """Update the destination write cap (bytes/s, or None for unlimited) live."""
        self.write_limit = float(rate) if rate and rate > 0 else None
        self.write_limiter.set_rate(self.write_limit)
        self.log(f"write limit: {fmt_rate(self.write_limit) if self.write_limit else 'unlimited'}")

    def set_read_limit(self, rate):
        """Update the disk read cap (bytes/s, or None for unlimited) live."""
        self.read_limit = float(rate) if rate and rate > 0 else None
        self.read_limiter.set_rate(self.read_limit)
        self.log(f"read limit: {fmt_rate(self.read_limit) if self.read_limit else 'unlimited'}")

    def set_window_lines(self, n):
        """Set how many recent-file lines each worker's section keeps (the newest are kept).
        0 = automatic: the sections grow or shrink to fill the console."""
        with self.dash.lock:
            if n == 0:
                self.lines_auto = True
                return
            self.lines_auto = False
            self.file_lines = n
            for w in self.workers:
                w.win_lines = deque(list(w.win_lines)[-n:], maxlen=n)

    def set_workers(self, n, manual=False):
        """Change how many workers run: more start at once, fewer stop when they finish their folder."""
        n = max(1, min(MAX_WORKERS, n))
        if manual and self.auto:
            self.auto = None
            self.log("workers: you chose a number, so automatic tuning is off")
        self.target_workers = n
        self.log(f"workers: now {n}" + ("" if n >= len(self.live_workers()) else
                                        " (the extra ones stop after the folder they are on)"))
        self.ensure_workers()

    def live_workers(self):
        return [w for w in self.workers if w.n == 0 or (w.thread is not None and w.thread.is_alive())]

    def handle_key(self, k):
        msg = None
        with self.keys_lock:
            if self.entry:  # typing a new limit: digits/rate, Backspace, Enter saves, Esc cancels
                name, digits = self.entry
                what = {"b": "folders", "B": "files", "l": "lines", "w": "workers",
                        "o": "write limit", "i": "read limit"}[name]
                if k in ("\r", "\n"):
                    self.entry = None
                    if name in ("o", "i"):
                        if digits:
                            try:
                                rate = parse_byte_rate(digits)
                            except ValueError as exc:
                                msg = f"{what} invalid ({digits}): {exc}"
                            else:
                                if name == "o":
                                    self.pending_write_limit = rate
                                else:
                                    self.pending_read_limit = rate
                                msg = f"{what}: changing to {fmt_rate(rate) if rate else 'unlimited'}"
                        else:
                            msg = f"{what} unchanged"
                    elif digits:
                        n = int(digits)
                        if name == "l":
                            self.pending_lines = n
                            msg = ("panel lines: filling the console" if n == 0
                                   else f"panel now shows the last {n} file lines")
                        elif name == "w":
                            self.pending_workers = max(1, min(MAX_WORKERS, n))
                            msg = f"workers: changing to {self.pending_workers} (1 to {MAX_WORKERS})"
                        else:
                            if name == "b":
                                self.pause_folders = n
                            else:
                                self.pause_files = n
                            msg = (f"now pausing after every {n} {what}" if n
                                   else f"now never pausing for {what} (no limit)")
                    else:
                        msg = "limit unchanged"
                elif k == "\x1b":
                    self.entry = None
                    msg = "limit change cancelled"
                elif k in ("\x08", "\x7f"):
                    self.entry = (name, digits[:-1])
                elif name in ("o", "i"):
                    if (k.isalnum() or k in "./") and len(digits) < 16:
                        self.entry = (name, digits + k)
                elif k.isdigit() and len(digits) < 6:
                    self.entry = (name, digits + k)
            elif k in ("b", "B", "l") or (k == "w" and not self.analyze_only):
                self.entry = (k, "")
            elif k in ("o", "O", "i", "I") and not self.analyze_only:
                self.entry = (k.lower(), "")
            elif k in ("+", "=", "-", "_") and not self.analyze_only:  # one worker more or fewer
                base = self.pending_workers or self.target_workers
                self.pending_workers = max(1, min(MAX_WORKERS, base + (1 if k in "+=" else -1)))
                msg = (f"workers: {self.pending_workers}" if self.pending_workers != base
                       else f"workers stay at {base} (1 to {MAX_WORKERS})")
            elif k == "p":
                if self.paused:
                    self.resume_request = True
                else:
                    self.pause_request = True
                    msg = "pausing at the next file"
            elif k in ("\r", "\n"):
                self.resume_request = True
            elif k == "q":
                self.quit_after_file = True
                msg = "quit requested: stops after the file in progress"
            elif k == "Q":
                self.quit_now = True
                msg = "QUIT NOW: stopping; the file in progress resumes on the next run"
        if msg:
            self.log(msg)

    def key_bar(self):
        """The hotkey row at the bottom of the panel."""
        with self.keys_lock:
            entry, fp, fl = self.entry, self.pause_folders, self.pause_files
            after, now = self.quit_after_file, self.quit_now
        if entry:
            name, digits = entry
            what = {"b": "pause every N folders", "B": "pause every N files",
                    "l": "file lines per worker section", "w": "number of workers",
                    "o": "write cap (e.g. 50, 50M, 500K)",
                    "i": "read cap (e.g. 50, 50M, 500K)"}[name]
            extra = {"l": "   0 = fill the console", "w": f"   1 to {MAX_WORKERS}",
                     "o": "   0 = unlimited", "i": "   0 = unlimited"}.get(name, "   0 = never")
            tail = "   Enter saves   Esc cancels   Backspace deletes" + extra
            return [(BOLD + YELLOW, f"new {what}: "), (BOLD, (digits or "") + "_"), (DIM, tail)]
        status = "QUIT NOW requested   " if now else "quit after this file requested   " if after else ""
        wl = fmt_rate(self.write_limit) if self.write_limit else "unlimited"
        rl = fmt_rate(self.read_limit) if self.read_limit else "unlimited"
        return [(BOLD, "Keys: "), (CYAN, "[b]"), ("", " pause every N folders  "), (CYAN, "[B]"),
                ("", " every N files  "), (CYAN, "[p]"), ("", " pause  "), (CYAN, "[Enter]"), ("", " resume  "),
                (CYAN, "[l]"), ("", " lines  "), (CYAN, "[+]"), ("", "/"), (CYAN, "[-]"), ("", " workers  "),
                (CYAN, "[w]"), ("", " set  "), (CYAN, "[o]"), ("", " write cap  "), (CYAN, "[i]"), ("", " read cap  "),
                (YELLOW, "[q]"), ("", " quit after this file  "), (RED, "[Q]"), ("", " quit now   "),
                (YELLOW, status),
                (DIM, f"limits: folders {fp or 'never'}, files {fl or 'never'}, "
                      f"lines {'fill console' if self.lines_auto else self.file_lines}, "
                      f"workers {self.target_workers}, write {wl}, read {rl}")]

    def mode_label(self):
        if self.analyze_only:
            return "ANALYSIS (moves nothing)"
        if self.dry:
            return "DRY RUN (moves nothing)"
        return "RUN"

    def mode_color(self):
        if self.analyze_only:
            return BLUE
        return YELLOW if self.dry else GREEN

    def count(self, key):
        with self.cnt_lock:
            self.counts[key] = self.counts.get(key, 0) + 1

    def bump(self, attr, n=1):
        """Add to a shared counter (workers run at the same time)."""
        with self.cnt_lock:
            setattr(self, attr, getattr(self, attr) + n)
            return getattr(self, attr)

    def conn(self):
        assert self.db is not None, "database not open"
        return self.db

    def open_db(self):
        self.work.mkdir(parents=True, exist_ok=True)
        # one connection shared by the worker threads; db_lock lets one use it at a time
        self.db = sqlite3.connect(str(self.work / "mover.sqlite"), timeout=30, check_same_thread=False)
        self.db.executescript(SCHEMA)
        self.db.commit()
        secs, files, nbytes = self.db.execute(
            "SELECT total_seconds, total_files, total_bytes FROM stats WHERE id = 1").fetchone()
        self.base_seconds, self.base_files, self.base_bytes = secs, files, nbytes
        self.refresh_overall()

    def open_db_readonly(self):
        """Dry runs read a saved analysis but never write to the work folder."""
        path = self.work / "mover.sqlite"
        if path.exists():
            try:
                self.db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=30,
                                          check_same_thread=False)
            except sqlite3.Error:
                self.db = None
            self.refresh_overall()

    def refresh_overall(self):
        """Count the files the database tracks, by what was done to them across all runs."""
        if self.db is None:
            return
        try:
            with self.db_lock:
                by_status = dict(self.db.execute("SELECT status, COUNT(*) FROM files GROUP BY status").fetchall())
        except sqlite3.Error:  # no table yet (fresh work folder) or unreadable: nothing to show
            return
        overall = {key: by_status.get(status, 0) for status, key in (
            ("moved", "move"), ("replaced", "replace"), ("superseded", "superseded"),
            ("dup_removed", "dup_remove"), ("skipped", "skip"))}
        with self.stats_lock:
            self.overall = overall

    def set_file(self, folder, rel, status, size=None, dest=None, reason=None, inc=0):
        if self.dry:
            return
        db = self.conn()
        transferred = size or 0
        with self.db_lock:
            db.execute(
                "INSERT INTO files (folder, relpath, status, src_size, dest_path, reason, attempts, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(folder, relpath) DO UPDATE SET status=excluded.status, src_size=excluded.src_size, "
                "dest_path=excluded.dest_path, reason=excluded.reason, "
                "attempts=files.attempts + excluded.attempts, updated_at=excluded.updated_at",
                (folder, rel, status, size, dest, reason, inc, now()),
            )
            if status in TRANSFER_STATUSES:
                db.execute("UPDATE stats SET total_files = total_files + 1, total_bytes = total_bytes + ? "
                           "WHERE id = 1", (transferred,))
            db.commit()
        self.refresh_overall()
        # the file is no longer in flight: its bytes move from inflight to the finished totals in one step
        with self.stats_lock:
            self.inflight_bytes = 0
            if status in TRANSFER_STATUSES:
                self.session_files += 1
                self.session_bytes += transferred
            if status in HANDLED_STATUSES:
                self.session_handled += transferred
                self.folder_handled += transferred

    def save_settings(self):
        """Remember this command's source, destination and search settings for the next command."""
        settings = {"source": str(self.src), "dest": str(self.dst), "depth": self.max_depth,
                    "patterns": self.patterns, "types": self.types, "quarantine": str(self.quarantine),
                    "kind": self.kind}
        db = self.conn()
        with self.db_lock:
            db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('settings', ?)", (json.dumps(settings),))
            db.commit()

    def set_folder(self, name, status, remaining=None):
        if self.dry:
            return
        finished = None if status == "in_progress" else now()
        db = self.conn()
        with self.db_lock:
            db.execute(
                "INSERT INTO folders (name, status, started_at, finished_at, remaining) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET status=excluded.status, finished_at=excluded.finished_at, "
                "remaining=excluded.remaining",
                (name, status, now(), finished, remaining),
            )
            db.commit()

    # ----- file filter ------------------------------------------------------

    def matches(self, filename):
        if self.patterns is None:
            return True
        name = filename.lower()
        return any(fnmatch.fnmatchcase(name, p) for p in self.patterns)

    # ----- initial analysis -------------------------------------------------

    def scan(self, all_folders):
        """Walk each folder within the search depth; record every file, one folder at a time."""
        data = {}
        n = len(all_folders)
        files_so_far = bytes_so_far = 0
        self.scanning = True
        self.scan_counts = (0, n, 0, 0)
        for i, name in enumerate(all_folders, 1):
            root = str(self.src / name)
            self.win_folder = ("Scanning", name, i, n)
            rows = []
            for path, depth, fn in iter_files(root, self.max_depth):
                try:
                    size = os.path.getsize(lp(path))
                except OSError:
                    continue
                rel = os.path.relpath(path, root).replace("\\", "/")
                rows.append((rel, ext_of(fn), size, depth))
            data[name] = rows
            total_b = sum(r[2] for r in rows)
            hit = [r for r in rows if self.matches(r[0].rsplit("/", 1)[-1])]
            files_so_far += len(rows)
            bytes_so_far += total_b
            self.scan_counts = (i, n, files_so_far, bytes_so_far)
            self.event(f"scan {i}/{n} [{name}]: {len(rows):,} files, {fmt_size(total_b)} | "
                       f"matching -P: {len(hit):,} files, {fmt_size(sum(r[2] for r in hit))}",
                       short=f"{name}: {len(rows):,} files, {fmt_size(total_b)}, "
                             f"matching -P {len(hit):,}")
        self.scanning = False
        return data

    def covers(self, saved, wanted):
        """Does a scan saved at depth `saved` contain everything needed for depth `wanted`?"""
        if saved == 0:
            return True
        return wanted != 0 and saved >= wanted

    def load_scan(self):
        if self.db is None:
            return None
        db = self.conn()
        row = db.execute("SELECT value FROM meta WHERE key = 'scan_depth'").fetchone()
        if row is None:
            return None
        saved = int(row[0])
        if not self.covers(saved, self.max_depth):
            self.log(f"Saved analysis was made with search depth {saved or 'unlimited'}; "
                     f"needs depth {self.max_depth or 'unlimited'}, so it will be redone")
            return None
        src = db.execute("SELECT value FROM meta WHERE key = 'scan_source'").fetchone()
        if src and src[0] != str(self.src):
            self.log(f"Saved analysis is for a different source ({src[0]}); it will be redone")
            return None
        when = db.execute("SELECT value FROM meta WHERE key = 'scan_time'").fetchone()
        self.analysis_note = f"saved analysis (made {when[0] if when else 'unknown time'})"
        data = {}
        for folder, rel, ext, nbytes, depth in db.execute(
                "SELECT folder, relpath, ext, bytes, depth FROM scan_files"):
            if self.max_depth and depth > self.max_depth:
                continue
            data.setdefault(folder, []).append((rel, ext, nbytes, depth))
        return data

    def store_scan(self, data):
        db = self.conn()
        db.execute("DELETE FROM scan_files")
        db.executemany(
            "INSERT INTO scan_files (folder, relpath, ext, bytes, depth) VALUES (?, ?, ?, ?, ?)",
            [(f, rel, ext, nbytes, depth) for f, rows in data.items() for rel, ext, nbytes, depth in rows])
        db.executemany("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", [
            ("scan_depth", str(self.max_depth)),
            ("scan_time", now()),
            ("scan_source", str(self.src)),
        ])
        db.commit()
        self.write_analysis_csv(data)

    def write_analysis_csv(self, data):
        out = self.work / "analysis.csv"
        totals = {}
        with open(out, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["folder", "file_type", "files", "bytes", "search_depth"])
            for name in sorted(data):
                agg = {}
                for _rel, ext, nbytes, _depth in data[name]:
                    rec = agg.setdefault(ext, [0, 0])
                    rec[0] += 1
                    rec[1] += nbytes
                for ext in sorted(agg):
                    w.writerow([name, ext, agg[ext][0], agg[ext][1], self.max_depth or "unlimited"])
                    t = totals.setdefault(ext, [0, 0])
                    t[0] += agg[ext][0]
                    t[1] += agg[ext][1]
            for ext in sorted(totals):
                w.writerow(["TOTAL", ext, totals[ext][0], totals[ext][1], self.max_depth or "unlimited"])
        self.log(f"Analysis saved: {out}")

    def get_scan(self, all_folders):
        if not self.rescan:
            data = self.load_scan()
            if data is not None:
                self.phase = "using saved analysis"
                self.log(f"Using the {self.analysis_note} (add -r/--rescan to redo it)")
                return data
        if self.analyze_only:
            self.phase = "analysing source"
            head = "Initial analysis"
        else:
            self.phase = "no saved analysis yet, analysing first"
            head = "No saved analysis to use, so analysing first"
        self.log(f"{head}: scanning {len(all_folders)} source folder(s) one by one, "
                 f"in processing order, search depth {self.max_depth or 'unlimited'}")
        data = self.scan(all_folders)
        if self.dry:
            # a dry run still saves the analysis for later runs; it never touches the sources or the
            # destination, so it reopens the work database for writing
            if self.db is not None:
                self.db.close()
            self.open_db()
            self.save_settings()
        self.store_scan(data)
        return data

    def set_plan(self, data, folders):
        self.plan_files = self.plan_bytes = self.plan_folders = 0
        self.plan_folder_bytes = {}
        for name in folders:
            hit = False
            fb = 0
            for rel, _ext, nbytes, _depth in data.get(name, []):
                if self.matches(rel.rsplit("/", 1)[-1]):
                    self.plan_files += 1
                    self.plan_bytes += nbytes
                    fb += nbytes
                    hit = True
            self.plan_folders += int(hit)
            self.plan_folder_bytes[name] = fb

    def save_plan(self):
        """Store the planned totals (files, bytes, bytes per folder) in the database so the ETAs use the same
        numbers on resume, and read what earlier runs already handled."""
        plan = {"files": self.plan_files, "bytes": self.plan_bytes, "folders": self.plan_folder_bytes,
                "depth": self.max_depth, "patterns": self.patterns}
        db = self.conn()
        db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('plan', ?)", (json.dumps(plan),))
        db.commit()
        marks = ",".join("?" * len(HANDLED_STATUSES))
        row = db.execute(f"SELECT COALESCE(SUM(src_size), 0) FROM files WHERE status IN ({marks})",
                         HANDLED_STATUSES).fetchone()
        self.handled_base = row[0] or 0

    def begin_folder(self, name):
        """Reset the folder's ETA counters; what it already handled comes from the database."""
        base = 0
        if not self.dry and self.db is not None:
            marks = ",".join("?" * len(HANDLED_STATUSES))
            with self.db_lock:
                row = self.conn().execute(
                    f"SELECT COALESCE(SUM(src_size), 0) FROM files WHERE folder = ? AND status IN ({marks})",
                    (name, *HANDLED_STATUSES)).fetchone()
            base = row[0] or 0
        with self.stats_lock:
            self.folder_plan = self.plan_folder_bytes.get(name, 0)
            self.folder_base = base
            self.folder_handled = 0

    def log_inventory(self, data, all_folders, folders):
        types = {}
        for name in all_folders:
            for _rel, ext, nbytes, _depth in data.get(name, []):
                rec = types.setdefault(ext, [0, 0, 0])
                rec[0] += 1
                rec[1] += nbytes
        all_files = sum(v[0] for v in types.values())
        all_bytes = sum(v[1] for v in types.values())
        self.type_totals = types
        self.scan_files_total = all_files
        self.scan_bytes_total = all_bytes
        self.log(f"Inventory by file type (all source folders, search depth {self.max_depth or 'unlimited'}):")
        self.log(f"  {'Type':<12}{'Files':>12}{'Size':>14}")
        ranked = sorted(types.items(), key=lambda kv: -kv[1][1])
        limit = self.types_limit or len(ranked)
        for k, (ext, (files, nbytes, _)) in enumerate(ranked):
            # the screen shows the biggest types; the log file keeps every line
            self.log(f"  {ext:<12}{files:>12,}{fmt_size(nbytes):>14}", console=k < limit)
        if len(ranked) > limit:
            self.log(f"  ... {len(ranked) - limit} more file type(s), all in analysis.csv and the log")
        self.log(f"  {'Total':<12}{all_files:>12,}{fmt_size(all_bytes):>14}")
        pat = "all files" if self.patterns is None else " | ".join(self.patterns)
        self.log(f"To move this run: {self.plan_files:,} files, {fmt_size(self.plan_bytes)} "
                 f"in {self.plan_folders} of {len(folders)} folder(s)  [-P: {pat}]")
        self.log(f"Not matching -P (stay on source): {all_files - self.plan_files:,} files, "
                 f"{fmt_size(all_bytes - self.plan_bytes)}")

    # ----- statistics and dashboard -----------------------------------------

    def flush_seconds(self):
        """Save all-time running time. Called every FLUSH_EVERY seconds and at exit."""
        if self.dry or self.db is None:
            return
        with self.stats_lock:
            total = self.base_seconds + (time.monotonic() - self.session_start)
        with self.db_lock:
            self.conn().execute("UPDATE stats SET total_seconds = ? WHERE id = 1", (total,))
            self.conn().commit()
        self.last_flush = time.monotonic()

    def show_progress(self, label, done, size):
        """What the panel's 'Now' row shows while a file is being compared or copied."""
        self.current = (label, done, size)
        self.track(label, done)
        self.heartbeat()

    def track(self, label, done):
        """Remember recent progress so the panel can show the speed right now. Also where Q takes effect."""
        self.drain_keys()
        if self.quit_now or self.abort:
            raise KeyboardInterrupt  # same path as Ctrl+C: the partial copy stays and resumes next run
        now = time.monotonic()
        with self.stats_lock:
            w = self.me()
            last = getattr(w, "ph_last", None)
            if last and last[2] == label and 0 < now - last[0] < 5.0 and done >= last[1]:
                key = phase_of(label)
                if key:  # bytes and time of this step, per worker
                    self.phase_tot[key][0] += done - last[1]
                    self.phase_tot[key][1] += now - last[0]
                    dq = self.phase_recent[key]
                    dq.append((now, done - last[1], now - last[0]))
                    while dq and now - dq[0][0] > PHASE_RECENT:
                        dq.popleft()
            w.ph_last = (now, done, label)
            if label != self.now_label:  # a different file or step: start measuring again
                self.now_label = label
                self.now_samples.clear()
            self.now_samples.append((now, done))
            while len(self.now_samples) > 2 and now - self.now_samples[0][0] > NOW_WINDOW:
                self.now_samples.popleft()

    def now_rate(self, worker=None):
        """Bytes per second over the last NOW_WINDOW seconds; 0 if nothing moved, None if not measured yet.
        For one worker (the calling thread's by default)."""
        w = worker or self.me()
        with self.stats_lock:
            samples = list(w.now_samples)
        if len(samples) < 2:
            return None
        (t0, b0), (t1, b1) = samples[0], samples[-1]
        if time.monotonic() - t1 > NOW_WINDOW:
            return 0.0  # no progress for a while: stalled
        return (b1 - b0) / (t1 - t0) if t1 > t0 else None

    def phase_speed(self, key):
        """(speed over the last minute, session average) in bytes/s for one step, per worker; None if no data."""
        with self.stats_lock:
            now = time.monotonic()
            dq = self.phase_recent[key]
            rb = sum(b for t, b, d in dq if now - t <= PHASE_RECENT)
            rs = sum(d for t, b, d in dq if now - t <= PHASE_RECENT)
            tb, ts = self.phase_tot[key]
        return (rb / rs if rs >= 1 else None), (tb / ts if ts >= 1 else None)

    def phase_rows(self):
        """Panel rows comparing the speed of copying with the speed of the SHA-256 reads."""
        cols = {"copy": GREEN, "readcopy": MAGENTA, "readsrc": CYAN, "compare": YELLOW}
        with self.stats_lock:
            secs = {k: v[1] for k, v in self.phase_tot.items()}
        total = sum(secs.values())
        show = [k for k in PHASES if secs[k] >= 1 and (k != "compare" or secs[k] >= 1)] or ["copy", "readcopy", "readsrc"]
        speeds, share = [(DIM, f"{'Steps':<9}")], [(DIM, f"{'':<9}")]
        for k in show:
            now_, avg = self.phase_speed(k)
            speeds += [(BOLD + cols[k], f"{PHASES[k]} "), (BOLD, f"{fmt_rate(now_) if now_ else '-'}"),
                       (DIM, f" ({fmt_rate(avg) if avg else '-'} avg)   ")]
            share += [(cols[k], f"{PHASES[k]} {100 * secs[k] / total:.0f}%   " if total else f"{PHASES[k]} -   ")]
        speeds.append((DIM, "per worker, last minute"))
        share.append((DIM, "share of worker time"))
        return [speeds, share]

    def total_now_rate(self):
        """Right-now speed of all workers together; None until one of them has a measurement."""
        rates = [r for r in (self.now_rate(w) for w in list(self.workers)) if r is not None]
        return sum(rates) if rates else None

    def work_progress(self):
        """Bytes of finished files plus partial credit for the files in progress, counting every step of the job:
        copying, reading the copy back and reading the source (a third each). Used by the auto-tuner so the
        hashing and everything else that has to be done counts, not only the copy. Call with stats_lock held."""
        credit = 0.0
        for w in list(self.workers):
            cur = w.current
            if not cur or w.inflight_bytes <= 0:
                continue  # between files, or still comparing/probing a file that exists on the destination
            label, done, size = cur
            step = 1 if label.endswith(" [copy]") else 2 if label.endswith(" [source]") else 0
            credit += (step * size + min(done, size)) / 3.0
        return self.session_bytes + credit

    def inflight_total(self):
        """Bytes copied so far of the files being copied now, all workers. Call with stats_lock held."""
        return sum(w.inflight_bytes for w in list(self.workers))

    def heartbeat(self, done=None):
        """Called from the copy and hash loops so long files still save progress."""
        if time.monotonic() - self.last_flush >= FLUSH_EVERY:
            self.flush_seconds()

    def update_rates(self):
        """Recalculate average speeds (session and all-time). Called every RATE_EVERY seconds."""
        with self.stats_lock:
            elapsed = time.monotonic() - self.session_start
            total_elapsed = self.base_seconds + elapsed
            session_bytes = self.session_bytes + self.inflight_total()
            total_bytes = self.base_bytes + session_bytes
            self.session_rate = session_bytes / elapsed if elapsed > 0 else None
            self.total_rate = total_bytes / total_elapsed if total_elapsed > 0 else None

    def tune(self):
        """-A: try worker counts, measure the combined end-to-end speed, settle on the best.
        Everything counts (copy, hashing the copy and the source, comparing, switching files); a stretch is left out
        only while the wanted number of workers is not running, something is paused or no folders are queued. One more worker is kept only if it is clearly faster (AUTO_GAIN);
        fewer workers are preferred when they are about as fast. The choice is re-tested later."""
        a = self.auto
        if not a or not self.pool_ready or self.dry or self.analyze_only:
            return
        now = time.monotonic()
        with self.stats_lock:
            total = self.work_progress()
            files = self.session_files
        last = a.get("last")
        a["last"] = (now, total)
        lastf, a["lastf"] = a.get("lastf", files), files
        if last is not None and now - last[0] < 2.0 and not self.paused:
            # time, bytes and files at each worker count, whether or not the stretch counts for the decision
            h = a.setdefault("hist", {}).setdefault(self.target_workers, {"t": 0.0, "b": 0, "f": 0})
            h["t"] += now - last[0]
            h["b"] += max(0, total - last[1])
            h["f"] += max(0, files - lastf)
        live = self.live_workers()
        # Every step of the job counts (copy, hashing both files, comparing, moving on to the next file), so the
        # only stretches left out are the ones where the number of workers is not what is being tested.
        ok = (len(live) == self.target_workers and not self.paused and not self.entry
              and not self.folder_q.empty() and last is not None and now - last[0] < 2.0)
        a["why"] = ("" if ok else "paused" if self.paused else
                    "waiting for all workers to start" if len(live) != self.target_workers else
                    "no more folders queued" if self.folder_q.empty() else "")
        st = a["state"]
        if st == "start":
            a.update(state="measure", n=self.target_workers, res={}, settle=now + AUTO_SETTLE, t=0.0, b=0)
            return
        if st == "settled":
            if now >= a["retest"]:
                a.update(state="measure", res={}, settle=now + AUTO_SETTLE, t=0.0, b=0)
                self.log(f"auto workers: testing again from {self.target_workers}")
            return
        if now < a["settle"] or not ok:
            return
        a["t"] += now - last[0]
        a["b"] += max(0, total - last[1])
        if a["t"] < AUTO_WINDOW:
            return
        n, rate = a["n"], a["b"] / a["t"]
        res = a["res"]
        res[n] = rate
        self.log(f"auto workers: {n} worker{'s' if n > 1 else ''} moved {fmt_rate(rate)} over {fmt_hms(a['t'])}")
        nxt = next_count(res, n, a["max"])
        if nxt is not None and nxt != n:
            a.update(n=nxt, settle=now + AUTO_SETTLE, t=0.0, b=0)
            self.set_workers(nxt)
            return
        pick = pick_count(res)
        a.update(state="settled", n=pick, retest=now + AUTO_RETEST)
        self.log("auto workers: settled on " + str(pick) + "  ("
                 + ", ".join(f"{k}: {fmt_rate(v)}" for k, v in sorted(res.items())) + ")")
        if pick != self.target_workers:
            self.set_workers(pick)

    def auto_box(self):
        """Panel rows of the auto-tune stat box (status, best/current/next, a table per worker count), or []."""
        a = self.auto
        if not a:
            return []
        try:
            cols = shutil.get_terminal_size((120, 30)).columns
        except OSError:
            cols = 120
        W = max(64, min(112, cols - 8))  # inner width
        now = time.monotonic()
        res = a.get("res", {})
        best = best_count(res)
        state = a["state"]
        n = a.get("n", self.target_workers)
        live_rate = (a["b"] / a["t"]) if state == "measure" and a.get("t", 0) >= 1 else None
        if state == "settled":
            status = [(BOLD + CYAN, "SETTLED")]
        elif a.get("why"):
            status = [(BOLD + YELLOW, "WAITING"), (YELLOW, f" {a['why']}")]
        else:
            status = [(BOLD + GREEN, "RUNNING")]

        def wk(c):
            return f"{c} worker{'s' if c != 1 else ' '}"
        if best is None:
            best_cells = [(DIM, "not measured yet")]
        else:
            best_cells = [(BOLD, f"{wk(best)}   "), (BOLD + GREEN, fmt_rate(res[best]))]
        if state == "measure":
            cur_cells = [(BOLD, f"{wk(n)}   "), (BOLD + BLUE, fmt_rate(live_rate) if live_rate else "measuring"),
                         (DIM, f"   {fmt_hms(a['t'])} of {fmt_hms(AUTO_WINDOW)}")]
            cand = next_count({**res, n: live_rate} if live_rate else res, n, a["max"]) if res or live_rate else None
            left = max(0.0, AUTO_WINDOW - a["t"]) + max(0.0, a["settle"] - now)
            nxt_cells = ([(BOLD, f"{wk(cand)}"), (DIM, f"   in {fmt_hms(left)}, if this speed holds")]
                         if cand and cand != n else [(BOLD, "settle on the best"), (DIM, f"   in {fmt_hms(left)}")])
        elif state == "settled":
            r = self.total_now_rate()
            cur_cells = [(BOLD, f"{wk(self.target_workers)}   "),
                         (BOLD + BLUE, (fmt_rate(r) + " right now") if r else "measuring")]
            nxt_cells = [(BOLD, "test again"), (DIM, f"   in {fmt_hms(max(0.0, a['retest'] - now))}")]
        else:
            cur_cells = [(BOLD, wk(self.target_workers))]
            nxt_cells = [(DIM, "waiting to start")]

        def row(cells, label=""):
            room, clipped = W - 1 - len(label), []  # a row never runs past the border
            for colour, text in cells:
                if room <= 0:
                    break
                clipped.append((colour, text[:room]))
                room -= len(text)
            used = len(label) + sum(len(t) for _, t in clipped) + 1
            return [(CYAN, "\u2502 "), (DIM, label)] + clipped + [("", " " * max(0, W - used)), (CYAN, "\u2502")]
        title = [(CYAN, "\u250c\u2500 "), (BOLD + CYAN, "Auto tune"), (CYAN, " \u2500 ")] + status
        title += [(CYAN, " " + "\u2500" * max(0, W - 15 - sum(len(t) for _, t in status)) + "\u2510")]
        rows = [title, row(best_cells, "Best so far  "), row(cur_cells, "Testing now  "
                                                          if state != "settled" else "Using now    "),
                row(nxt_cells, "Next         ")]
        # one line per worker count that has been used: time, data, speeds
        hist = a.get("hist", {})
        if hist:
            head = f"{'workers':<9}{'time used':>10}{'files':>8}{'moved':>11}{'avg speed':>13}{'test speed':>13}{'per worker':>13}{'vs best':>9}"
            rows.append(row([(DIM, head)]))
            top = res[best] if best is not None else None
            for k in sorted(hist):
                h = hist[k]
                avg = h["b"] / h["t"] if h["t"] >= 1 else None
                test = res.get(k) or (live_rate if k == n and state == "measure" else None)
                rel = f"{(test / top - 1) * 100:+.0f}%" if test and top else ""
                mark = (" best" if k == best else " testing" if (k == n and state == "measure") else
                        " using" if k == self.target_workers else "")
                colour = GREEN if k == best else BLUE if k == self.target_workers else ""
                cells = [(BOLD + colour, f"{k:<9}"), ("", f"{fmt_hms(h['t']):>10}{h['f']:>8,}{fmt_size(h['b']):>11}"),
                         ("", f"{fmt_rate(avg) if avg else '-':>13}"),
                         (BOLD + colour, f"{fmt_rate(test) if test else '-':>13}"),
                         ("", f"{fmt_rate(test / k) if test else '-':>13}"),
                         (colour, f"{rel:>9}"), (colour, mark)]
                rows.append(row(cells))
            rows.append(row([(DIM, "avg = finished data / time at that count; test = full-cycle speed in the test window, decides the winner")]))
        rows.append([(CYAN, "\u2514" + "\u2500" * W + "\u2518")])
        return rows

    def auto_text(self):
        """Short panel text for the auto-tuner, or ''."""
        a = self.auto
        if not a:
            return ""
        if a["state"] == "settled":
            return f"auto: settled on {a['n']}"
        if a["state"] == "measure":
            return f"auto: testing {a['n']} ({fmt_hms(a['t'])}/{fmt_hms(AUTO_WINDOW)})"
        return "auto: starting"

    def _ticker(self):
        while not self._stop.wait(self.refresh_every):
            self.drain_keys()
            self.ensure_workers()
            self.tune()
            if time.monotonic() - self.last_rate >= RATE_EVERY:
                self.update_rates()
                self.last_rate = time.monotonic()
            self.dash.refresh()

    @staticmethod
    def done_cells(c, deferred):
        """One Done line's counters as (colour, text) segments. c is None until the database has been read."""
        def v(key):
            return "--" if c is None else str(c.get(key, 0))
        return [
            ("", "move "), (GREEN, f"{v('move'):<7}"),
            ("", "replace "), (YELLOW, f"{v('replace'):<7}"),
            ("", "quarantine "), (MAGENTA, f"{v('superseded'):<7}"),
            ("", "dup removed "), (CYAN, f"{v('dup_remove'):<7}"),
            ("", "skip "), (RED if c and c.get("skip") else DIM, f"{v('skip'):<7}"),
            ("", "deferred "), (DIM, deferred),
        ]

    def worker_status(self, w):
        """What a worker is doing right now, as (WORD, colour) for the badge in its header."""
        if self.paused:
            return "PAUSED", BOLD + YELLOW
        cur = w.current
        if cur:
            label = cur[0]
            if label.endswith(" [copy]"):
                return "HASHING COPY", BOLD + MAGENTA
            if label.endswith(" [source]"):
                return "HASHING SOURCE", BOLD + CYAN
            if label.endswith("to compare"):
                return "COMPARING", BOLD + YELLOW
            if label.endswith("durations"):
                return "CHECKING LENGTH", BOLD + YELLOW
            return "COPYING", BOLD + GREEN
        if w.idle:
            return ("FINISHED" if self.folder_q.empty() else "WAITING"), DIM
        return "PREPARING", DIM

    def worker_rows(self, w, multi):
        """Panel rows of one worker: its folder, its last file lines and the file it is copying.
        With one worker this is the plain Folder section; with several each gets a block of its own."""
        rows = []
        cur = w.current
        if w.win_folder:
            word, name, i, n = w.win_folder
            title = f"Worker {w.n + 1}   {word} {i}/{n}   " if multi else f"{word} {i}/{n}   "
            word_, col_ = self.worker_status(w)
            rows += [RULE, [(BOLD + CYAN, title), (BOLD, name), ("", "   "), (col_, f"[{word_}]")]]
        elif multi:
            word_, col_ = self.worker_status(w)
            rows += [RULE, [(BOLD + CYAN, f"Worker {w.n + 1}   "), (col_, f"[{word_}]"),
                            (DIM, "   no more folders" if w.idle and self.folder_q.empty() else "")]]
        lines = list(w.win_lines)
        for code, text in lines:
            if code == "sep":  # a folder marker: its lines follow it until the next marker
                rows.append([(CYAN, f"  \u2500\u2500 {text} \u2500\u2500")])
                continue
            head, _, tail = text.partition(" ")
            rows.append([(code or CYAN, f"  {head:<10} "), ("", tail.lstrip())])
        for _ in range(self.file_lines - len(lines)):
            rows.append([("", "")])
        if self.analyze_only:
            return rows
        if cur:
            label, done, size = cur
            action, shown = describe_now(label)
            rate = self.now_rate(w)
            eta = (size - done) / rate if rate else None
            head = [(BOLD + CYAN, "Now      "), (BOLD, f"{action}  "), ("", shown)]
            if action == "copying":
                head.append((DIM, f"   to {self.dst / label.split('/', 1)[0]}"))  # the folder it lands in
            rows += ([] if multi else [RULE]) + [head,
                     [(CYAN, bar(done / size if size else 1.0)),
                      (BOLD, f"  {fmt_size(done)} of {fmt_size(size)}"),
                      (BLUE, f"   {fmt_rate(rate)} right now"),
                      (DIM, f"   ETA {fmt_hms(eta)}" if eta is not None else "")]]
        elif multi:
            rows += [[("", "")], [("", "")]]  # keep the block the same height whether it is copying or not
        return rows

    def dash_lines(self):
        """Rows of the live panel: plain text, lists of (colour, text) pieces, or RULE.
        Runs under the dashboard lock."""
        rows = []
        cur = self.current
        workers = list(self.workers)
        multi = self.target_workers > 1 or len(self.live_workers()) > 1  # one section per worker
        now_rate = self.total_now_rate()  # all workers together (the one worker's own speed with -W 1)
        self.dash.frame = (f"{self.mode_label()}  |  {self.phase}", BOLD + self.mode_color())
        patterns = "every file" if self.patterns is None else " | ".join(self.patterns)
        rows += [
            [(DIM, "from   "), ("", str(self.src))],
            [(DIM, "to     "), ("", str(self.dst))],
            [(DIM, "depth  "), (BOLD, str(self.max_depth or "unlimited")), (DIM, "     -P "), (CYAN, patterns)],
            [(DIM, "skips  "), (YELLOW if self.skipped else DIM, f"{self.skipped} skipped"),
             (DIM, "     list "), ("", str(self.work / "skipped_files.csv"))],
        ]
        if self.write_limit or self.read_limit:
            rows.append([
                (DIM, "limits "),
                (DIM, "write "),
                (BOLD + YELLOW if self.write_limit else DIM,
                 fmt_rate(self.write_limit) if self.write_limit else "unlimited"),
                (DIM, "     read "),
                (BOLD + YELLOW if self.read_limit else DIM,
                 fmt_rate(self.read_limit) if self.read_limit else "unlimited"),
            ])
        if self.scan_counts and (self.analyze_only or self.scanning):
            done, n, files, nbytes = self.scan_counts
            rows += [RULE, [(BOLD, "Analysed "), (CYAN, bar(done / n if n else 1.0)),
                            (BOLD, f" {done}/{n} folders"), (GREEN, f"   {files:,} files"),
                            (GREEN, f"   {fmt_size(nbytes)}")]]
        if not self.analyze_only:
            with self.stats_lock:
                s_el = time.monotonic() - self.session_start
                t_el = self.base_seconds + s_el
                s_files = self.session_files
                inflight = self.inflight_total()
                s_bytes = self.session_bytes + inflight  # includes the files copying right now
                t_files = self.base_files + s_files
                t_bytes = self.base_bytes + s_bytes
                s_rate, t_rate = self.session_rate, self.total_rate
                # ETA inputs: planned bytes minus what is handled (earlier runs + this session + the files copying now)
                handled_live = self.handled_base + self.session_handled + inflight
                project_left = self.plan_bytes - handled_live
                w0 = workers[0]
                folder_left = w0.folder_plan - w0.folder_base - w0.folder_handled - w0.inflight_bytes
            pct = min(100.0, 100.0 * t_bytes / self.plan_bytes) if self.plan_bytes else 0.0
            fd, ft = self.folders_done, self.folders_total
            c = self.counts
            decided = "Would" if self.dry else "Done"
            rows += [
                RULE,
                [(BOLD, "Folders  "), (CYAN, bar(fd / ft if ft else 1.0)), (BOLD, f" {fd}/{ft} done    "),
                 (RED if self.errors else GREEN, f"errors {self.errors}"), ("", "    "),
                 (YELLOW if c.get("skip") else GREEN, f"skipped {c.get('skip', 0)}")],
                [(BOLD, "Planned  "), (CYAN, bar(pct / 100.0)), (BOLD, f" {pct:5.1f}% moved"),
                 (DIM, f"    of {self.plan_files:,} files, {fmt_size(self.plan_bytes)}")],
                RULE,
                [(DIM, f"{'':<9}{'total':<18}this session")],
                [(BOLD, f"{'Time':<9}"), (CYAN, f"{fmt_hms(t_el):<18}"), (CYAN, fmt_hms(s_el))],
                [(BOLD, f"{'Files':<9}"), (GREEN, f"{t_files:,}".ljust(18)), (GREEN, f"{s_files:,}")],
                [(BOLD, f"{'Size':<9}"), (GREEN, fmt_size(t_bytes).ljust(18)), (GREEN, fmt_size(s_bytes))],
                [(BOLD, f"{'Speed':<9}"), (BLUE, fmt_rate(t_rate).ljust(18)), (BLUE, fmt_rate(s_rate)),
                 (DIM, "   average, refreshed every 10 s   "), (BOLD + BLUE, f"now {fmt_rate(now_rate)}")],
                *self.phase_rows(),
                # ETA: remaining planned bytes at the session's average speed (right-now speed until it is known)
                [(BOLD, f"{'ETA':<9}"),
                 (DIM, "project "), (BOLD, "n/a in a dry run" if self.dry else fmt_eta(project_left, s_rate or now_rate)),
                 (DIM, f"  ({fmt_size(max(0, project_left))} left)")]
                + ([(DIM, "     workers "), (BOLD, f"{len(self.live_workers())} running, {self.target_workers} wanted"),
                       (CYAN, ("  " + self.auto_text()) if self.auto else "")]
                   if multi or self.auto else
                   [(DIM, "     folder "), (BOLD, "n/a in a dry run" if self.dry else
                                            "nothing to move" if w0.folder_plan == 0 else
                                            fmt_eta(folder_left, s_rate or now_rate))]),
                *self.auto_box(),
                RULE,
                [(BOLD, f"{decided:<9}"), ("", "all runs  ")] + self.done_cells(self.overall, "-"),
                [(BOLD, f"{decided:<9}"), ("", "session   ")] + self.done_cells(c, str(c.get("deferred", 0))),
            ]
        shown = workers[:max(1, self.target_workers)] if multi else workers[:1]
        if multi:  # live workers beyond the wanted number (stopping after their folder) stay on screen too
            shown = [w for w in workers if w.n < self.target_workers or w.n in {x.n for x in self.live_workers()}]
        for w in shown:
            rows += self.worker_rows(w, multi)
        if self.keys_live and not self.analyze_only:
            # the hotkey row wraps onto as many rows as the console is wide
            inner = shutil.get_terminal_size((120, 25)).columns - 1 - 4
            rows += [RULE] + wrap_segments(self.key_bar(), inner)
        if self.lines_auto:
            # each worker section takes its share of the rows the rest of the box leaves, so the box fills
            # the console (_draw keeps lines - 3 rows of body); the next frame uses the new size
            room = shutil.get_terminal_size((120, 25)).lines - 3
            nb = max(1, len(shown))
            want = max(1, (room - (len(rows) - self.file_lines * nb)) // nb)
            if want != self.file_lines:
                self.set_window_lines(0)  # keep auto on
                with self.dash.lock:
                    self.file_lines = want
                    for w in workers:
                        w.win_lines = deque(list(w.win_lines)[-want:], maxlen=want)
        return rows

    # ----- analysis of content ----------------------------------------------

    def duration(self, path):
        """Seconds of playback from ffprobe, or None if unreadable."""
        try:
            r = subprocess.run(
                [self.ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                capture_output=True, text=True, timeout=120, creationflags=NO_WINDOW,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if r.returncode != 0 or not r.stdout.strip():
            return None
        try:
            value = float(r.stdout.strip().splitlines()[0])
        except ValueError:
            return None
        return value if value > 0 else None

    def decide(self, src, dst):
        """Return (action, reason). Actions: move, dup_remove, replace, superseded, skip."""
        if not os.path.exists(lp(dst)):
            return "move", "new on destination"

        ssz = os.path.getsize(lp(src))
        dsz = os.path.getsize(lp(dst))
        if ssz == dsz:
            sh = file_hash(src, lambda n: self.show_progress(f"{src.name}: reading source to compare", n, ssz),
                           limiter=self.read_limiter, abort_check=self._check_abort)
            dh = file_hash(dst, lambda n: self.show_progress(f"{src.name}: reading destination to compare", n, dsz),
                           limiter=self.read_limiter, abort_check=self._check_abort)
            if sh == dh:
                return "dup_remove", "identical copy already on destination"

        rule = KINDS[self.kind]["conflict"]
        if rule == "larger" or rule == "newer":
            if rule == "larger":
                a_, b_ = ssz, dsz
                what = f"{ssz} vs {dsz} bytes"
            else:
                a_, b_ = os.path.getmtime(lp(src)), os.path.getmtime(lp(dst))
                what = "modified times differ by %.0f s" % abs(a_ - b_)
                a_, b_ = (a_, b_) if abs(a_ - b_) > 1.0 else (0, 0)
            if a_ > b_:
                return "replace", f"source is {'larger' if rule == 'larger' else 'newer'} ({what}): replaces destination"
            if b_ > a_:
                return "superseded", (f"destination is {'larger' if rule == 'larger' else 'newer'} ({what}): "
                                      f"source copy quarantined")
            return "skip", f"name conflict, contents differ, {rule} rule cannot decide ({what}): both kept, REVIEW"
        if rule != "duration" or src.suffix.lower() not in VIDEO_EXTS:
            return "skip", "name conflict, contents differ: both kept, REVIEW" if rule == "keep" else \
                "name conflict, non-video, contents differ"

        self.show_progress(f"{src.name}: reading video durations", 0, ssz)
        sd, dd = self.duration(src), self.duration(dst)
        if sd is None or dd is None:
            return "skip", "name conflict, duration unreadable (possibly truncated)"

        # "same length" = within --min-diff-seconds; "longer" = more than that.
        # "not smaller" = at least the other size, allowing --min-diff-pct percent.
        same_len = abs(sd - dd) <= self.min_secs
        src_longer = sd - dd > self.min_secs
        dst_longer = dd - sd > self.min_secs
        if (src_longer or same_len) and size_at_least(ssz, dsz, self.min_pct):
            return "replace", (f"source {'longer' if src_longer else 'same length'} "
                               f"({sd:.1f}s vs {dd:.1f}s) and not smaller ({ssz} vs {dsz} bytes): "
                               f"replaces destination")
        if (dst_longer or same_len) and size_at_least(dsz, ssz, self.min_pct):
            return "superseded", (f"destination {'longer' if dst_longer else 'same length'} "
                                  f"({dd:.1f}s vs {sd:.1f}s) and not smaller: source copy quarantined")
        return "skip", (f"durations {sd:.1f}s vs {dd:.1f}s, sizes {ssz} vs {dsz} bytes: "
                        f"no replace rule applies, both kept, REVIEW")

    # ----- copying ----------------------------------------------------------

    def _check_abort(self):
        self.drain_keys()
        if self.quit_now or self.abort:
            raise KeyboardInterrupt

    def copy_verified(self, src, final, label, before_commit=None):
        """Copy src to final via a resumable partial file. Verified before rename."""
        partial = final.with_name(final.name + PARTIAL_SUFFIX)
        os.makedirs(lp(final.parent), exist_ok=True)

        st = os.stat(lp(src))
        size, mtime = st.st_size, st.st_mtime
        offset = os.path.getsize(lp(partial)) if os.path.exists(lp(partial)) else 0
        if offset > size:
            os.remove(lp(partial))
            offset = 0
        if offset:
            self.event(f"  resuming {label} from {fmt_size(offset)} of {fmt_size(size)}",
                       short=f"resuming {label} from {fmt_size(offset)}")

        with self.stats_lock:
            self.inflight_bytes = offset
        sync_every = lambda: (FSYNC_EVERY if not self.write_limit
                              else max(1024 * 1024, min(FSYNC_EVERY, int(self.write_limit * 2))))

        def on_chunk(_n, copied_total):
            done = offset + copied_total
            with self.stats_lock:
                self.inflight_bytes = done  # totals count these bytes while the file copies
            self.current = (label, done, size)
            self.track(label, done)
            self.heartbeat()

        with open(lp(src), "rb") as fi, open(lp(partial), "ab") as fo:
            fi.seek(offset)
            throttled_copy_stream(
                fi,
                fo,
                chunk_size=CHUNK,
                read_limiter=self.read_limiter,
                write_limiter=self.write_limiter,
                on_chunk=on_chunk,
                fsync_every=sync_every,
                abort_check=self._check_abort,
            )
            fo.flush()
            os.fsync(fo.fileno())

        st2 = os.stat(lp(src))
        if st2.st_size != size or st2.st_mtime != mtime:
            os.remove(lp(partial))
            raise RuntimeError("source changed during copy; partial discarded")
        # the check reads both files in full, so show its progress for each one
        if os.path.getsize(lp(partial)) != size:
            os.remove(lp(partial))
            raise RuntimeError("hash mismatch after copy; partial discarded, will retry")
        ph = file_hash(partial, lambda n: self.show_progress(f"{label} [copy]", n, size),
                       limiter=self.read_limiter, abort_check=self._check_abort)
        sh = file_hash(src, lambda n: self.show_progress(f"{label} [source]", n, size),
                       limiter=self.read_limiter, abort_check=self._check_abort)
        if ph != sh:
            os.remove(lp(partial))
            raise RuntimeError("hash mismatch after copy; partial discarded, will retry")

        os.utime(lp(partial), (mtime, mtime))
        if before_commit:
            before_commit()
        os.replace(lp(partial), lp(final))

    def quarantine_path(self, folder, rel):
        base = self.quarantine / folder / rel
        if base.exists():
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            base = base.with_name(f"{base.stem}.{stamp}{base.suffix}")
        return base

    def process_file(self, folder, rel, src, dst):
        action, reason = self.decide(src, dst)
        self.current = None  # comparing is done; a copy sets its own progress
        self.event(f"[{folder}] {rel}: {action.upper()} - {reason}",
                   short=f"{action.upper():<10} {rel}")
        if self.dry:
            self.count(action)
            if action in ("move", "replace", "superseded"):
                self.bump("dry_bytes", os.path.getsize(lp(src)))
            return

        size = os.path.getsize(lp(src))
        label = f"{folder}/{rel}"
        self.current = (label, 0, size)
        try:
            if action == "move":
                self.set_file(folder, rel, "copying", size, str(dst))
                self.copy_verified(src, dst, label)
                self.set_file(folder, rel, "moved", size, str(dst), reason)
                os.remove(lp(src))
            elif action == "replace":
                old_q = self.quarantine_path(folder, rel)
                self.set_file(folder, rel, "copying", size, str(dst))
                self.copy_verified(src, dst, label, before_commit=lambda: move_into_place(dst, old_q))
                self.set_file(folder, rel, "replaced", size, str(dst), reason)
                os.remove(lp(src))
            elif action == "superseded":
                q = self.quarantine_path(folder, rel)
                self.set_file(folder, rel, "copying", size, str(q))
                self.copy_verified(src, q, label)
                self.set_file(folder, rel, "superseded", size, str(q), reason)
                os.remove(lp(src))
            elif action == "dup_remove":
                self.set_file(folder, rel, "dup_removed", size, str(dst), reason)
                os.remove(lp(src))
            else:
                self.set_file(folder, rel, "skipped", size, str(dst), reason)
                with self.stats_lock:
                    self.skipped += 1
                self.write_skip_list()  # the list is current while the run goes on
            self.count(action)
        except KeyboardInterrupt:
            raise
        except Exception as e:  # keep going; the file is retried on the next run
            self.event(f"  ERROR {rel}: {e}", short=f"ERROR {rel}: {e}")
            self.set_file(folder, rel, "error", size, str(dst), str(e), inc=1)
            self.bump("errors")
            self.write_skip_list()
        finally:
            self.current = None

    # ----- folders and run --------------------------------------------------

    def process_folder(self, name):
        src_dir = self.src / name
        dst_dir = self.dst / name
        if not dst_dir.exists():
            self.event(f"NEW FOLDER on destination: {dst_dir}" + (" (dry run, not created)" if self.dry else ""),
                       short=f"NEW      {name}: folder on destination")
        self.set_folder(name, "in_progress")
        self.begin_folder(name)

        for path, _depth, fn in iter_files(str(src_dir), self.max_depth):
            rel = os.path.relpath(path, src_dir).replace("\\", "/")
            if not self.matches(fn):
                self.bump("unselected")
                continue
            if IN_PROGRESS_RE.search(fn.lower()):
                self.event(f"[{name}] {rel}: DEFERRED - looks like an in-progress download",
                           short=f"DEFERRED   {rel} (in-progress download)")
                self.count("deferred")
                continue
            age = time.time() - os.path.getmtime(lp(path))
            if age < self.min_age:
                self.event(f"[{name}] {rel}: DEFERRED - modified {age / 60:.0f} min ago",
                           short=f"DEFERRED   {rel} (modified {age / 60:.0f} min ago)")
                self.count("deferred")
                continue
            self.process_file(name, rel, Path(path), dst_dir / rel)
            seen = self.bump("files_seen")
            self.me().files_seen += 1
            with self.keys_lock:
                every = self.pause_files
            due = every and seen % every == 0
            self.boundary(f"{seen} files" if due else None)

        left = [os.path.relpath(os.path.join(r, f), src_dir).replace("\\", "/")
                for r, _, fs in os.walk(str(src_dir)) for f in fs]
        if self.dry:
            self.event(f"[{name}] dry run: {len(left)} file(s) left on source",
                       short=f"LEFT     {name}: {len(left)} file(s) on source (dry run)")
            return
        if not left:
            for root, _dirs, _files in os.walk(str(src_dir), topdown=False):
                try:
                    os.rmdir(root)
                except OSError:
                    pass
            self.set_folder(name, "complete", 0)
            self.event(f"[{name}] COMPLETE - source folder removed", short=f"COMPLETE {name}: source folder removed")
        else:
            self.set_folder(name, "left_on_source", len(left))
            self.left_folders.append(name)
            beyond = sum(1 for r in left if self.max_depth and depth_of(r) > self.max_depth)
            not_matching = sum(1 for r in left
                               if (not self.max_depth or depth_of(r) <= self.max_depth)
                               and not self.matches(r.rsplit("/", 1)[-1]))
            other = len(left) - beyond - not_matching
            self.event(f"[{name}] {len(left)} file(s) left on source: {beyond} deeper than search depth, "
                       f"{not_matching} not matching -P, {other} skipped/deferred/error",
                       short=f"LEFT     {name}: {len(left)} on source, {not_matching} not matching -P")

    def run(self, only_folders):
        if not self.src.is_dir():
            sys.exit(f"Source does not exist: {self.src}")
        if not self.dst.is_dir():
            sys.exit(f"Destination does not exist (drive offline or wrong path?): {self.dst}")
        if os.path.splitdrive(str(self.quarantine))[0].lower() != os.path.splitdrive(str(self.dst))[0].lower():
            sys.exit(f"Quarantine must be on the destination drive (replaced files are renamed in place): "
                     f"{self.quarantine}")
        if KINDS[self.kind]["conflict"] == "duration" and shutil.which(self.ffprobe) is None and not os.path.exists(self.ffprobe):
            sys.exit(f"ffprobe not found ({self.ffprobe}). Install FFmpeg or pass --ffprobe <path>.")

        if not self.dry:
            self.open_db()
            self.save_settings()
        else:
            self.open_db_readonly()
        self.session_start = time.monotonic()
        self.last_flush = self.session_start
        self.last_rate = self.session_start
        self.log(f"=== {'analyze' if self.analyze_only else 'run'} start: {self.src} -> {self.dst}"
                 f"{' (DRY RUN)' if self.dry else ''}")
        if self.from_saved:
            self.log(f"Using saved settings for {', '.join(self.from_saved)} "
                     "(from the last analyze/run; give them on the command line to change)")
        if self.write_limit or self.read_limit:
            w_txt = fmt_rate(self.write_limit) if self.write_limit else "unlimited"
            r_txt = fmt_rate(self.read_limit) if self.read_limit else "unlimited"
            self.log(f"speed limits: write {w_txt}, read {r_txt}")

        loose = [e.name for e in self.src.iterdir() if e.is_file()]
        if loose:
            self.log(f"{len(loose)} loose file(s) directly in source root were NOT touched (not in a folder)")

        all_folders = sorted(e.name for e in self.src.iterdir() if e.is_dir())
        folders = [f for f in all_folders if not only_folders or f in only_folders]
        self.folders_total = self.total_folders = len(folders)
        if self.panel:
            self.dash.refresh()
            threading.Thread(target=self._ticker, daemon=True).start()
        if self.keys_live and not self.analyze_only:
            threading.Thread(target=read_keys, args=(self.key_q, self.keys_stop), daemon=True).start()
        try:
            self._work(all_folders, folders)
            self.phase = ("analysis complete, nothing moved" if self.analyze_only
                          else "dry run finished, nothing moved" if self.dry else "finished")
        except KeyboardInterrupt:
            self.phase = "stopped: " + STOP_NOTE[0]
            raise
        except StopRequested:
            self.phase = "stopped with q: the file in progress was finished, progress is saved"
        finally:
            self._stop.set()
            self.keys_stop.set()
            self.flush_seconds()
            self.end_panel()  # leaves the final box on screen

        if self.analyze_only:
            self.summary("analyze")
            return
        self.update_rates()
        if not self.dry:
            self.export_skipped()
        self.summary("dry run" if self.dry else "run")

    def _work(self, all_folders, folders):
        data = self.get_scan(all_folders)
        self.set_plan(data, folders)
        if not self.dry and not self.analyze_only:
            self.save_plan()
        self.log_inventory(data, all_folders, folders)
        if self.analyze_only:
            self.phase = "analysis complete, nothing moved"
            return

        self.phase = "checking files, nothing moved (dry run)" if self.dry else "moving files"
        self.log(f"{len(folders)} folder(s) to process, in this order: {', '.join(folders[:5])}"
                 + (" ..." if len(folders) > 5 else ""))
        self.n_folders = len(folders)
        for job in enumerate(folders, 1):
            self.folder_q.put(job)
        self.pool_ready = True
        self.log(f"workers: {self.target_workers} (each takes whole folders; w changes the number while running)")
        self.ensure_workers()
        stop = None
        try:
            try:
                self.worker_loop(self.workers[0])  # the main thread is worker 1
            except StopRequested as e:
                stop = e
            self.join_others()
        except KeyboardInterrupt:
            self.abort = True  # the other workers stop at their next chunk; their partial copies resume next run
            self.join_others(3.0)
            raise
        finally:
            self.pool_ready = False
        if self.thread_stop is not None and not isinstance(self.thread_stop, StopRequested):
            raise self.thread_stop
        if stop is not None:
            raise stop
        if self.thread_stop is not None:
            raise self.thread_stop

    def worker_loop(self, w):
        """Take folders off the shared list until none are left (or this worker is no longer wanted)."""
        self.tl.w = w
        while True:
            if w.n >= self.target_workers:  # w lowered the number: this one stops after its folder
                w.idle = True
                return
            try:
                idx, name = self.folder_q.get_nowait()
            except queue.Empty:
                w.idle = True
                return
            w.idle = False
            self.do_folder(w, idx, name)

    def _thread_main(self, w):
        try:
            self.worker_loop(w)
        except BaseException as e:  # Q or q pressed while this worker was busy
            with self.cnt_lock:
                if self.thread_stop is None or isinstance(e, KeyboardInterrupt):
                    self.thread_stop = e
            if isinstance(e, KeyboardInterrupt):
                self.abort = True
        finally:
            w.idle = True

    def ensure_workers(self):
        """Start worker threads up to the wanted number (the ticker and the w key call this)."""
        if not self.pool_ready or self.abort or self.quit_now or self.quit_after_file or self.paused:
            return
        with self.pool_lock:
            for n in range(1, self.target_workers):
                while len(self.workers) <= n:
                    self.workers.append(Worker(len(self.workers), self.file_lines))
                w = self.workers[n]
                if (w.thread is None or not w.thread.is_alive()) and not self.folder_q.empty():
                    w.idle = False
                    w.thread = threading.Thread(target=self._thread_main, args=(w,), daemon=True)
                    w.thread.start()

    def join_others(self, timeout=None):
        end = None if timeout is None else time.monotonic() + timeout
        while any(w.thread is not None and w.thread.is_alive() for w in self.workers[1:]):
            if end is not None and time.monotonic() > end:
                return
            time.sleep(0.1)

    def do_folder(self, w, idx, name):
        total = self.n_folders
        with self.dash.lock:  # the panel shows this folder now; the previous folder's lines are dimmed and
            # scroll off one by one as this folder's files are processed
            w.win_folder = ("Folder", name, idx, total)
            w.win_lines = deque(((c if c == "sep" else DIM, t) for c, t in w.win_lines), maxlen=self.file_lines)
            w.win_lines.append(("sep", f"{name}  ({idx}/{total})"))  # marks where this folder's lines start
        files_before = w.files_seen
        try:
            self.process_folder(name)
        except (KeyboardInterrupt, StopRequested):
            raise
        except Exception as e:
            self.event(f"[{name}] FOLDER ERROR: {e}", short=f"{name}: FOLDER ERROR {e}")
            self.set_folder(name, "error")
            self.bump("errors")
        self.bump("folders_done")
        counted = w.files_seen > files_before  # folders with nothing to look at (e.g. only other types) don't count
        worked = self.bump("folders_worked") if counted else 0
        with self.keys_lock:
            every = self.pause_folders
        due = counted and every and worked % every == 0 and not self.folder_q.empty()
        self.boundary(f"{worked} folders with files" if due else None)

    def summary(self, kind):
        """Closing summary for a run, a dry run, or an analysis."""
        elapsed = time.monotonic() - self.session_start
        c = self.counts
        pat = "every file" if self.patterns is None else " | ".join(self.patterns)
        title = {"analyze": "ANALYSIS SUMMARY", "dry run": "DRY RUN SUMMARY", "run": "RUN SUMMARY"}[kind]

        def row(label, value, warn=False):
            self.log(f"  {label:<34}{value}", YELLOW if warn else "")

        self.log(f"===== {title} =====")
        self.log(f"  source {self.src}  ->  dest {self.dst}")
        self.log(f"  search depth {self.max_depth or 'unlimited'}   -P {pat}")
        self.log(f"  analysis used: {self.analysis_note}")
        self.log(f"  time this session {fmt_hms(elapsed)}")
        self.log(f"  full log: {self.logfile}")

        if kind == "analyze":
            row("files found", f"{self.scan_files_total:,}  ({fmt_size(self.scan_bytes_total)})")
            row("matching -P (would move)", f"{self.plan_files:,}  ({fmt_size(self.plan_bytes)})")
            row("folders with matches", f"{self.plan_folders} of {self.total_folders}")
            ranked = sorted(self.type_totals.items(), key=lambda kv: -kv[1][1])
            limit = self.types_limit or len(ranked)
            for ext, (n, nbytes, _) in ranked[:limit]:
                row(f"  type {ext}", f"{n:,}  ({fmt_size(nbytes)})")
            if len(ranked) > limit:
                row("  other types", f"{len(ranked) - limit} more (all in analysis.csv)")
            row("analysis file", str(self.work / "analysis.csv"))
            self.log("  nothing was moved")
            return

        if kind == "dry run":
            row("would move (new)", f"{c.get('move', 0):,}")
            row("would replace (longer copy)", f"{c.get('replace', 0):,}")
            row("would quarantine (shorter copy)", f"{c.get('superseded', 0):,}")
            row("would remove (identical copy)", f"{c.get('dup_remove', 0):,}")
            row("would skip (needs review)", f"{c.get('skip', 0):,}", warn=c.get("skip", 0) > 0)
            row("total data to move", fmt_size(self.dry_bytes))
            row("deferred (in progress/recent)", f"{c.get('deferred', 0):,}")
            row("not matching -P", f"{self.unselected:,}")
            row("folders to process", f"{self.folders_total}")
            self.log("  nothing was changed")
            return

        avg = self.session_bytes / elapsed if elapsed > 0 else None
        row("moved (new)", f"{c.get('move', 0):,}")
        row("replaced (longer copy)", f"{c.get('replace', 0):,}")
        row("quarantined (shorter copy)", f"{c.get('superseded', 0):,}")
        row("duplicates removed from source", f"{c.get('dup_remove', 0):,}")
        row("skipped (needs review)", f"{c.get('skip', 0):,}", warn=c.get("skip", 0) > 0)
        row("errors", f"{self.errors:,}", warn=self.errors > 0)
        row("deferred (in progress/recent)", f"{c.get('deferred', 0):,}")
        row("not matching -P", f"{self.unselected:,}")
        row("moved this session", f"{self.session_files:,} files  ({fmt_size(self.session_bytes)})")
        row("average speed this session", fmt_rate(avg))
        row("folders done", f"{self.folders_done} of {self.folders_total}")
        row("folders left on source", f"{len(self.left_folders)}", warn=bool(self.left_folders))
        row("skipped/error list",
            str(self.work / "skipped_files.csv") if (c.get("skip") or self.errors) else "none")

    def write_skip_list(self):
        """Rewrite skipped_files.csv from the database (all runs so far), silently."""
        out = self.work / "skipped_files.csv"
        with self.db_lock:  # also keeps two workers from writing the file at once
            rows = self.conn().execute(
                "SELECT folder, relpath, status, reason, src_size, dest_path FROM files "
                "WHERE status IN ('skipped', 'error') ORDER BY folder, relpath").fetchall()
            with open(out, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["folder", "relpath", "status", "reason", "source_bytes", "destination_path"])
                w.writerows(rows)
        return len(rows), out

    def export_skipped(self):
        n, out = self.write_skip_list()
        self.log(f"{n} skipped/error file(s) listed in {out}")


INTERRUPTS = [0]
CLEANUP_SECONDS = 5.0  # after the first Ctrl+C, the process exits within this time no matter what
ANNOUNCE = [lambda text: print(text, flush=True)]  # replaced by the dashboard's log once a run starts
STOP_NOTE = ["progress is saved after each file"]  # what a Ctrl+C leaves behind; set per mode


class StopRequested(BaseException):
    """Raised between files when q was pressed: the run ends cleanly. BaseException, so the
    'except Exception' handlers around each file and folder do not swallow it."""


def read_keys(q, stop):
    """Thread: reads keypresses from the console into a queue. Arrow and function keys are skipped."""
    while not stop.is_set():
        if msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):  # first of two codes for arrows and function keys
                msvcrt.getwch()
                continue
            q.put(ch)
        else:
            stop.wait(0.05)


def watchdog_exit():
    print("\nSaving took too long and was cut short. Every finished file is already saved; "
          "run the same command again to resume.", flush=True)
    os._exit(130)


def on_interrupt(signum, frame):
    """First Ctrl+C: stop the run (progress is already saved per file).
    A watchdog guarantees the process exits even if cleanup hangs.
    Second Ctrl+C: exit immediately."""
    INTERRUPTS[0] += 1
    if INTERRUPTS[0] >= 2:
        os._exit(130)
    watchdog = threading.Timer(CLEANUP_SECONDS, watchdog_exit)
    watchdog.daemon = True
    watchdog.start()
    ANNOUNCE[0](f"Ctrl+C received, stopping ({STOP_NOTE[0]}), up to {CLEANUP_SECONDS:.0f}s. "
                "Press Ctrl+C again to exit now.")
    raise KeyboardInterrupt


def lock_or_exit(path):
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT)
    try:
        os.lseek(fd, 0, 0)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)  # released by the OS if this process dies
    except OSError:
        sys.exit("Another stars_mover run is active (lock held).")
    return fd


def show_status(work):
    db_path = work / "mover.sqlite"
    if not db_path.exists():
        sys.exit("No state yet (nothing has been run).")
    db = sqlite3.connect(str(db_path), timeout=30)
    secs, files, nbytes = db.execute(
        "SELECT total_seconds, total_files, total_bytes FROM stats WHERE id = 1").fetchone()
    print(f"ALL TIME: running {fmt_hms(secs)}   files moved {files:,}   size moved {fmt_size(nbytes)}")
    saved = load_settings(work)
    if saved:
        pats = " | ".join(saved["patterns"]) if saved.get("patterns") else "every file"
        types = ", ".join(saved["types"]) if saved.get("types") else "not given"
        print(f"Saved settings (used when -s/-d/-D/-e/-P are left out): source {saved.get('source')}  "
              f"dest {saved.get('dest')}  depth {saved.get('depth') or 'unlimited'}  -e {types}  -P {pats}")
    depth = db.execute("SELECT value FROM meta WHERE key = 'scan_depth'").fetchone()
    when = db.execute("SELECT value FROM meta WHERE key = 'scan_time'").fetchone()
    if depth:
        print(f"Saved analysis: search depth {int(depth[0]) or 'unlimited'}, made {when[0] if when else '?'} "
              f"(see {work / 'analysis.csv'})")
        inv = db.execute("SELECT ext, COUNT(*), SUM(bytes) FROM scan_files GROUP BY ext "
                         "ORDER BY SUM(bytes) DESC").fetchall()
        for ext, n, b in inv:
            print(f"  {ext:<12}{n:>12,}{fmt_size(b):>14}")
    print("Folders:")
    for status, n in db.execute("SELECT status, COUNT(*) FROM folders GROUP BY status ORDER BY status"):
        print(f"  {status:16} {n}")
    print("Files:")
    for status, n, total in db.execute(
            "SELECT status, COUNT(*), COALESCE(SUM(src_size), 0) FROM files GROUP BY status ORDER BY status"):
        print(f"  {status:16} {n:8}  {fmt_size(total):>12}")
    skipped = db.execute(
        "SELECT folder, relpath, reason FROM files WHERE status IN ('skipped','error') ORDER BY folder, relpath"
    ).fetchall()
    print(f"Skipped/error ({len(skipped)}):")
    for folder, rel, reason in skipped[:200]:
        print(f"  [{folder}] {rel}  -- {reason}")
    if len(skipped) > 200:
        print(f"  ... {len(skipped) - 200} more in {work / 'skipped_files.csv'}")


NOW_WINDOW = 3.0  # seconds of history behind the "right now" speed in the panel
# files that are finished with: moved, replaced, quarantined, removed as duplicates, or skipped (left in place)
def wrap_segments(segs, width):
    """Split one row of coloured segments into rows no wider than width, breaking between words."""
    words = []
    for color, text in segs:
        for part in re.findall(r"\S+\s*|\s+", text):
            words.append((color, part))
    def closed(line):  # no trailing spaces, so the line is as wide as its words only
        while line and not line[-1][1].strip():
            line.pop()
        if line:
            line[-1] = (line[-1][0], line[-1][1].rstrip())
        return line

    lines, cur, cur_w = [], [], 0
    for color, part in words:
        if cur and cur_w + disp_width(part.rstrip()) > width:
            lines.append(closed(cur))
            cur, cur_w = [], 0
            if not part.strip():
                continue
        cur.append((color, part))
        cur_w += disp_width(part)
    if cur:
        lines.append(closed(cur))
    return lines or [[]]


HANDLED_STATUSES = ("moved", "replaced", "superseded", "dup_removed", "skipped")


def fmt_eta(left, rate):
    """Time to move `left` bytes at `rate` bytes per second. '--' until a speed is known."""
    if left <= 0:
        return "done"
    if not rate:
        return "--"
    secs = int(left / rate)
    if secs >= 86400:
        days, rest = divmod(secs, 86400)
        return f"{days}d {fmt_hms(rest)}"
    return fmt_hms(secs)


def phase_of(label):
    """Which step of the job a progress label belongs to, or None (e.g. reading video durations)."""
    if label.endswith(" [copy]"):
        return "readcopy"
    if label.endswith(" [source]"):
        return "readsrc"
    if label.endswith("to compare"):
        return "compare"
    if label.endswith("durations"):
        return None
    return "copy"


def describe_now(label):
    """What the panel's Now row says is happening, from the label of the file being worked on."""
    if label.endswith(" [copy]"):
        return "checking", label[:-7] + "  (reading the copy)"
    if label.endswith(" [source]"):
        return "checking", label[:-9] + "  (reading the source)"
    if label.endswith("to compare"):
        return "comparing", label
    if label.endswith("durations"):
        return "checking", label
    return "copying", label


def size_at_least(a, b, pct):
    """Is size a at least size b, allowing pct percent less?"""
    return a >= b * (1 - pct / 100.0)


def run_verify(work, args):
    """Check the saved state against the disk, read-only: every finished file is at its destination at
    the recorded size, no partial copies are left behind, no source copy remains, and folders marked
    complete really are gone from the source."""
    saved = load_settings(work)
    db_path = work / "mover.sqlite"
    if not db_path.exists() or not saved:
        print("Nothing to verify: no saved state yet (run has not started, or the state was reset).")
        return 1
    src_root, dst_root = Path(saved["source"]), Path(saved["dest"])
    db = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=30)
    rows = db.execute("SELECT folder, relpath, status, src_size, dest_path FROM files").fetchall()
    folder_rows = db.execute("SELECT name, status FROM folders").fetchall()
    db.close()
    colour = (not args.no_color) and sys.stdout.isatty() and "NO_COLOR" not in os.environ

    def out(text="", code=""):
        print(f"{code}{text}{RESET}" if code and colour else text)

    counts, problems, unfinished = {}, [], []
    checked = 0
    for folder, rel, status, size, dest_path in rows:
        counts[status] = counts.get(status, 0) + 1
        if status in ("copying", "error"):
            unfinished.append(f"[{folder}] {rel}: {status}")
            continue
        if status not in ("moved", "replaced", "superseded", "dup_removed"):
            continue  # skipped files stay where they are and are listed in skipped_files.csv
        checked += 1
        target = Path(dest_path) if dest_path else None
        if target is None or not target.exists():
            problems.append(f"[{folder}] {rel}: {status}, but not found at {dest_path}")
        elif size is not None and target.stat().st_size != size:
            problems.append(f"[{folder}] {rel}: {status}, destination is {target.stat().st_size:,} bytes, "
                            f"recorded {size:,}")
        if (src_root / folder / rel).exists():
            unfinished.append(f"[{folder}] {rel}: copied, but the source file is still there "
                              "(run the same command again to finish)")

    partials = []
    for folder in sorted({r[0] for r in rows}):
        root = dst_root / folder
        if root.is_dir():
            for dp, _dirs, fs in os.walk(lp(root)):
                partials += [os.path.join(dp, f) for f in fs if f.endswith(PARTIAL_SUFFIX)]
    for p in partials:
        unfinished.append(f"partial copy present: {p} (a copy in progress, or left by a stopped run)")

    fstat = {}
    for name, status in folder_rows:
        fstat[status] = fstat.get(status, 0) + 1
        if status == "complete" and (src_root / name).exists():
            problems.append(f"folder {name}: marked complete, but the source folder still exists")

    out("VERIFY (read-only, changes nothing)", BOLD + BLUE)
    out(f"from {src_root}   to {dst_root}")
    out("files: " + "   ".join(f"{k} {v:,}" for k, v in sorted(counts.items())))
    out("folders: " + "   ".join(f"{k} {v:,}" for k, v in sorted(fstat.items())))
    out(f"finished files checked on the destination: {checked:,}")
    if problems:
        out(f"PROBLEMS ({len(problems):,}):", BOLD + RED)
        for line in problems[:50]:
            out(f"  {line}", RED)
        if len(problems) > 50:
            out(f"  ... {len(problems) - 50:,} more", RED)
    else:
        out("No problems found: every finished file is at its destination at the recorded size, and no "
            "source copy was left behind.", GREEN)
    if unfinished:
        out(f"NOT FINISHED ({len(unfinished):,}) - run the same command again to finish:", BOLD + YELLOW)
        for line in unfinished[:20]:
            out(f"  {line}", YELLOW)
        if len(unfinished) > 20:
            out(f"  ... {len(unfinished) - 20:,} more", YELLOW)
    skipped = counts.get("skipped", 0)
    out(f"skipped (left in place for review): {skipped:,}   list: {work / 'skipped_files.csv'}",
        YELLOW if skipped else GREEN)
    return 1 if problems else 0


def name_matches(filename, patterns):
    """Does a file name match the -P globs? None = every file."""
    if patterns is None:
        return True
    name = filename.lower()
    return any(fnmatch.fnmatchcase(name, p) for p in patterns)


def load_settings(work):
    """Settings saved by the last analyze/run in this work folder, or {}."""
    db_path = work / "mover.sqlite"
    if not db_path.exists():
        return {}
    try:
        db = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=30)
        try:
            row = db.execute("SELECT value FROM meta WHERE key = 'settings'").fetchone()
        finally:
            db.close()
    except sqlite3.Error:
        return {}
    return json.loads(row[0]) if row else {}


def run_report(work, args):
    """Which file types would move and which would stay, from the saved analysis. Changes nothing."""
    db_path = work / "mover.sqlite"
    if not db_path.exists():
        print("No saved analysis yet. Run analyze (or run, which analyses first).")
        return 1
    db = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=30)
    meta = dict(db.execute("SELECT key, value FROM meta").fetchall())
    if "scan_depth" not in meta:
        db.close()
        print("No saved analysis yet. Run analyze (or run, which analyses first).")
        return 1
    saved_depth = int(meta["scan_depth"])
    depth = args.depth
    if saved_depth and (depth == 0 or depth > saved_depth):
        print(f"The saved analysis only covers search depth {saved_depth}; reporting depth {saved_depth}.")
        depth = saved_depth
    colour = (not args.no_color) and sys.stdout.isatty() and "NO_COLOR" not in os.environ

    def out(text="", code=""):
        print(f"{code}{text}{RESET}" if code and colour else text)

    move, stay = {}, {}   # ext -> [files, bytes] / [files, bytes, reasons]
    types = args.type_patterns
    for ext, rel, nbytes, d in db.execute("SELECT ext, relpath, bytes, depth FROM scan_files"):
        # every type in the analysis is listed: -e only decides which ones would move (as in run -e)
        if types and not any(fnmatch.fnmatchcase(ext, p) for p in types):
            reason = "not one of the -e types"
        elif depth and d > depth:
            reason = "deeper than search depth"
        elif not name_matches(rel.rsplit("/", 1)[-1], args.patterns):
            reason = "not matching -P"
        else:
            reason = None
        if reason is None:
            rec = move.setdefault(ext, [0, 0])
            rec[0] += 1
            rec[1] += nbytes
        else:
            rec = stay.setdefault(ext, [0, 0, set()])
            rec[0] += 1
            rec[1] += nbytes
            rec[2].add(reason)
    db.close()

    pat = "every file" if args.patterns is None else " | ".join(args.patterns)
    shown = ", ".join(args.ext) if args.ext else "all types"
    out(f"REPORT from the saved analysis (made {meta.get('scan_time', '?')})", BOLD + BLUE)
    out(f"search depth {depth or 'unlimited'}    -P {pat}    moving only: {shown}")

    def table(title, data, code, why):
        out()
        out(title, BOLD + code)
        if not data:
            out("  none", DIM)
            return
        out(f"  {'Type':<20}{'Files':>10}{'Size':>14}" + ("  Why" if why else ""), DIM)
        ranked = sorted(data.items(), key=lambda kv: -kv[1][1])
        limit = args.types or len(ranked)
        for ext, rec in ranked[:limit]:
            line = f"  {ext:<20}{rec[0]:>10,}{fmt_size(rec[1]):>14}"
            if why:
                note = ", ".join(sorted(rec[2]))
                if ext in move:
                    note += "  (part of this type still moves)"
                line += "  " + note
            out(line, code)
        if len(ranked) > limit:
            out(f"  ... {len(ranked) - limit} more file type(s); all in analysis.csv", DIM)
        out(f"  {'Total':<20}{sum(r[0] for r in data.values()):>10,}"
            f"{fmt_size(sum(r[1] for r in data.values())):>14}", BOLD + code)

    table("WILL MOVE to the destination", move, GREEN, why=False)
    table("WILL STAY on the source (not moved)", stay, RED, why=True)
    out()
    out(f"Would move {sum(r[0] for r in move.values()):,} files, {fmt_size(sum(r[1] for r in move.values()))}",
        BOLD + GREEN)
    out(f"Would stay {sum(r[0] for r in stay.values()):,} files, {fmt_size(sum(r[1] for r in stay.values()))}",
        BOLD + RED)
    out("Conflicts with files already on the destination are only found during a run or dry run.", DIM)
    return 0


RESET_FILES = ["mover.sqlite", "mover.sqlite-journal", "mover.sqlite-wal", "analysis.csv", "skipped_files.csv"]
RESET_LOGS = ["mover.log", "dry-run.log"]


def reset_local(work, args):
    """Delete this tool's saved state so the next run starts from scratch (it analyses first).
    The source and destination folders are never touched. Refuses while a run holds the lock."""
    if not work.is_dir():
        print(f"Nothing to clear: {work} does not exist.")
        return 0
    lock_fd = lock_or_exit(work / "mover.lock")  # exits if a run is active
    names = RESET_FILES + (RESET_LOGS if args.logs else [])
    present = [work / n for n in names if (work / n).exists()]
    if not present:
        print(f"Nothing to clear in {work}.")
        return 0
    print("This deletes these files from the work folder:")
    for p in present:
        print(f"  {p.name}  ({fmt_size(p.stat().st_size)})")
    print("All-time running time and file totals are reset too.")
    print("Your files on the source and destination folders are not touched.")
    if not args.yes:
        try:
            answer = input("Type yes to continue: ")
        except EOFError:
            answer = ""
        if answer.strip().lower() != "yes":
            print("Cancelled. Nothing was deleted.")
            return 1
    failed = 0
    for p in present:
        try:
            os.remove(lp(p))
        except OSError as e:
            failed += 1
            print(f"  could not delete {p.name}: {e}")
    os.close(lock_fd)
    print(f"Cleared {len(present) - failed} file(s). The next run starts fresh and analyses first.")
    return 1 if failed else 0


def kind_option(g):
    g.add_argument("-k", "--kind", choices=sorted(KINDS), default=None, metavar="KIND",
                   help="what is being moved, i.e. which profile of depth, file types and conflict rule applies: "
                        + ", ".join(sorted(KINDS)) + " (see the kinds command; default: the saved one, else video). "
                        "Each kind has its own default work folder.")


def build_parser():
    ap = argparse.ArgumentParser(
        prog="psmover",
        description="Resumable, verified file mover between drives, one folder at a time.",
        epilog="Every option has a short (-x) and a long (--name) form. "
               "Each command has its own help: psmover <command> -h",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("-V", "--version", action="version", version=f"psmover {__version__}")
    sub = ap.add_subparsers(dest="cmd", metavar="COMMAND", required=True)
    p_k = sub.add_parser(
        "kinds", help="list, add, change or remove kinds (profiles)",
        description="A kind is a profile for one sort of collection: search depth, default file types and what "
                    "happens when a file exists on both sides with different contents. With no options this lists "
                    "them. -a NAME creates a profile or changes one (or replaces a built-in one); options you "
                    "leave out keep their current value. -r NAME deletes a profile file. Profiles are .json files in the module's profiles folder; copy _template.json there to write one by hand.",
        epilog="examples:\n  psmover kinds\n"
               "  psmover kinds -a comics -D 0 -e cbz,cbr,pdf -c larger -m \"comic archives\"\n"
               "  psmover kinds -a video -D 2          (video, but one level deeper)\n  psmover kinds -r comics\n"
               "then: psmover run -k comics -s D:\\comics -d B:\\comics",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p_k.add_argument("-a", "--add", metavar="NAME", help="create or change this kind")
    p_k.add_argument("-r", "--remove", metavar="NAME", help="remove this kind of yours")
    p_k.add_argument("-D", "--depth", type=int, default=None, metavar="N",
                     help="folder levels searched below each top folder (0 = no limit)")
    p_k.add_argument("-e", "--types", default=None, metavar="TYPES",
                     help='default file types, e.g. "mp4,mkv" or globs like "*.cbz|*.pdf"; "*" = every file')
    p_k.add_argument("-c", "--conflict", choices=CONFLICT_RULES, default=None,
                     help="when a file exists on both sides with different contents: duration (longer video wins), "
                          "larger, newer, or keep (keep both, report)")
    p_k.add_argument("-m", "--about", default=None, metavar="TEXT", help="one-line description")
    p_k.add_argument("-F", "--profiles-dir", default=None, metavar="DIR",
                     help="folder of profile files (default: $PS_MOVER_PROFILES, else the profiles folder inside "
                          "the module)")

    def move_options(p):
        g = p.add_argument_group("where")
        g.add_argument("-s", "--source", metavar="DIR",
                       help="top folder to move from (default: the saved one), e.g. D:\\Pictures\\Saved\\tmpvids\\stars")
        g.add_argument("-d", "--dest", metavar="DIR",
                       help="destination root (default: the saved one), e.g. B:\\stars; matching folders are created inside it")

        g = p.add_argument_group("what to move")
        g.add_argument("-D", "--depth", type=int, default=None, metavar="N",
                       help="folder levels below each top folder to search: 1 = files directly inside "
                            "(default: the saved analysis's depth, else 1), 2 = also one level down, 0 = no limit")
        g.add_argument("-P", "--pattern", action="append", metavar="GLOBS",
                       help='file names to move: glob patterns separated by |, e.g. "*.mkv|*.mp4". '
                            "Case-insensitive. Default: every file. Can be repeated.")
        g.add_argument("-e", "--ext", action="append", metavar="TYPES",
                       help="shorthand for -P: --ext mp4,mkv means -P \"*.mp4|*.mkv\"")
        g.add_argument("-f", "--folder", action="append", metavar="NAME",
                       help="only process this top-level folder (repeatable)")

        g = p.add_argument_group("behaviour")
        g.add_argument("-r", "--rescan", action="store_true",
                       help="redo the initial analysis even if one is saved")
        g.add_argument("-n", "--dry-run", action="store_true",
                       help="show what would happen, change nothing")
        g.add_argument("-u", "--no-ui", action="store_true",
                       help="print every line to the console instead of the live panel "
                            "(the log file is always written)")
        g.add_argument("-c", "--no-color", action="store_true",
                       help="plain text output, no colours (colours are also off when output is piped)")
        g.add_argument("-R", "--refresh", type=float, default=0.2, metavar="SEC",
                       help="how often the live panel redraws, in seconds (default: 0.2)")
        g.add_argument("-L", "--lines", type=int, default=None, metavar="N",
                       help="recent-file lines the live panel shows before older ones scroll off "
                            "(default: fill the console height; the l key changes it while running)")
        g.add_argument("-T", "--types", type=int, default=10, metavar="N",
                       help="file types listed on screen in the inventory and summary, biggest first "
                            "(default: 10; 0 = all). The log file always has all of them.")
        kind_option(g)
        g.add_argument("-w", "--work-dir", metavar="DIR", default=None,
                       help="folder for mover.sqlite, mover.log, analysis.csv, skipped_files.csv, "
                            "mover.lock (default: the current folder if it already has a mover.sqlite, else ~/.ps_mover/<kind>)")

        g = p.add_argument_group("conflicts and tuning")
        g.add_argument("-a", "--min-age-minutes", type=float, default=15, metavar="MIN",
                       help="leave files modified more recently than this, e.g. active downloads (default: 15)")
        g.add_argument("-t", "--min-diff-seconds", type=float, default=1.5, metavar="SEC",
                       help="durations within this many seconds count as the same length (default: 1.5)")
        g.add_argument("-p", "--min-diff-pct", type=float, default=2.0, metavar="PCT",
                       help="a file may be this percent smaller and still count as not smaller (default: 2)")
        g.add_argument("-Q", "--quarantine", metavar="DIR",
                       help="where replaced/superseded files go; must be on the destination drive "
                            "(default: <dest>_superseded next to the destination folder)")
        g.add_argument("-F", "--ffprobe", default="ffprobe", metavar="PATH",
                       help="ffprobe program (default: ffprobe on PATH)")

    examples = ("examples:\n"
                "  psmover run -s \"D:\\Pictures\\Saved\\tmpvids\\stars\" -d \"B:\\stars\"\n"
                "  psmover run -s \"D:\\Pictures\\Saved\\tmpvids\\stars\" -d \"B:\\stars\" -P \"*.mkv|*.mp4\" -D 2\n"
                "  psmover run -s \"D:\\Pictures\\Saved\\tmpvids\\stars\" -d \"B:\\stars\" -e mp4 -n")
    p_run = sub.add_parser(
        "run", help="scan on the first run, then move or resume moving files",
        description="Move files from SOURCE to DEST, one top folder at a time. The first run analyses the "
                    "source and saves analysis.csv. Safe to stop at any time: run the same command to resume.",
        epilog=examples, formatter_class=argparse.RawDescriptionHelpFormatter)
    move_options(p_run)
    g = p_run.add_argument_group("pausing")
    g.add_argument("-b", "--pause-folders", type=int, default=0, metavar="N",
                   help="pause after every N folders; press Enter to continue, Ctrl+C to stop (default: never)")
    g.add_argument("-B", "--pause-files", type=int, default=0, metavar="N",
                   help="pause after every N files; press Enter to continue, Ctrl+C to stop (default: never)")
    g.add_argument("-W", "--workers", type=int, default=1, metavar="N",
                   help=f"folders processed at the same time, each by its own worker, 1 to {MAX_WORKERS} "
                        "(default: 1; the w key changes it while running). More workers can keep the drives "
                        "busier, but they can also slow each other down: compare on your own drives.")

    g.add_argument("-A", "--auto-workers", action="store_true",
                   help="find the best number of workers: starts at -W, tries one more and one fewer, "
                        "measures the combined end-to-end speed, copy and SHA-256 checks included (about 4 minutes each), and settles "
                        "on the fastest (fewest if about equal). Re-tests every 45 minutes. "
                        "Pressing w, + or - turns it off.")
    g.add_argument("-M", "--auto-max", type=int, default=4, metavar="N",
                   help="most workers -A will try (default: 4)")
    g = p_run.add_argument_group("speed limits")
    g.add_argument("-O", "--write-limit", type=parse_rate_arg, default=None, metavar="RATE",
                   help="max write speed to destination across all workers, to avoid stalling a disk "
                        "(bare number = MB/s, or K/M/G e.g. 50, 50M, 50MB/s, 500K, 1.5G; 0 = unlimited)")
    g.add_argument("-I", "--read-limit", type=parse_rate_arg, default=None, metavar="RATE",
                   help="max disk read speed across all workers (copy source reads and SHA-256 checks; "
                        "same format as -O; 0 = unlimited)")

    p_an = sub.add_parser(
        "analyze", help="scan and save analysis.csv; moves nothing",
        description="Count files in every top folder, per file type, within the search depth. "
                    "Writes analysis.csv and the scan database. Moves nothing.",
        epilog="examples:\n  psmover analyze -s \"D:\\Pictures\\Saved\\tmpvids\\stars\" -d \"B:\\stars\" -D 2",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    move_options(p_an)

    p_st = sub.add_parser(
        "status", help="show all-time totals, saved analysis, progress and skipped files",
        description="Read the work folder and print all-time totals, the saved analysis, folder and file "
                    "progress, and the skipped/error list. Changes nothing.",
        epilog="examples:\n  psmover status",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    kind_option(p_st)
    p_st.add_argument("-w", "--work-dir", metavar="DIR", default=None,
                      help="folder holding mover.sqlite (default: the current folder if it already has a mover.sqlite, else ~/.ps_mover/<kind>)")

    p_rs = sub.add_parser(
        "reset", help="clear saved progress and analysis, for a fresh start",
        description="Delete this tool's saved state in the work folder (mover.sqlite, analysis.csv, "
                    "skipped_files.csv), so the next run starts from scratch and analyses first. "
                    "Source and destination folders are never touched; leftover .mover-partial files "
                    "on the destination are kept. Refuses while a run is active.",
        epilog="examples:\n  psmover reset\n  psmover reset -l -y",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    g = p_rs.add_argument_group("where")
    kind_option(g)
    g.add_argument("-w", "--work-dir", metavar="DIR", default=None,
                   help="folder holding the saved state (default: the current folder if it already has a mover.sqlite, else ~/.ps_mover/<kind>)")
    g = p_rs.add_argument_group("what to clear")
    g.add_argument("-l", "--logs", action="store_true", help="also delete mover.log and dry-run.log")
    g.add_argument("-y", "--yes", action="store_true", help="do not ask for confirmation")

    p_vf = sub.add_parser(
        "verify", help="check the moved files against the saved state, read-only",
        description="Check every finished file is at its destination at the recorded size, no partial copies "
                    "are left, no source copy remains, and completed folders are gone from the source. "
                    "Uses the saved source and destination. Changes nothing; exit code 1 if there are problems.",
        epilog="examples:\n  psmover verify",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    g = p_vf.add_argument_group("where")
    kind_option(g)
    g.add_argument("-w", "--work-dir", metavar="DIR", default=None,
                   help="folder holding the saved state (default: the current folder if it already has a mover.sqlite, else ~/.ps_mover/<kind>)")
    g = p_vf.add_argument_group("output")
    g.add_argument("-c", "--no-color", action="store_true", help="plain text output, no colours")

    p_rp = sub.add_parser(
        "report", help="which file types would move and which would stay, from the saved analysis",
        description="Report on the saved analysis without scanning or moving anything: each file type that "
                    "would move to the destination and each that would stay on the source, with sizes. "
                    "-P and -D default to the saved settings from the last analyze/run.",
        epilog="examples:\n  psmover report\n  psmover report -e mp4,mkv\n"
               "  psmover report -e \"part*\" -c",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    g = p_rp.add_argument_group("where")
    kind_option(g)
    g.add_argument("-w", "--work-dir", metavar="DIR", default=None,
                   help="folder holding the saved analysis (default: the current folder if it already has a mover.sqlite, else ~/.ps_mover/<kind>)")
    g = p_rp.add_argument_group("what to report")
    g.add_argument("-e", "--ext", action="append", metavar="TYPES",
                   help="only these file types would move, e.g. mp4,mkv or part* (repeatable); "
                        "every other type is listed as staying, as in run -e")
    g.add_argument("-P", "--pattern", action="append", metavar="GLOBS",
                   help="what will move: glob patterns separated by |, e.g. \"*.mkv|*.mp4\" "
                        "(default: the saved -P)")
    g.add_argument("-D", "--depth", type=int, default=None, metavar="N",
                   help="search depth to report (default: the saved one)")
    g.add_argument("-T", "--types", type=int, default=20, metavar="N",
                   help="file types listed per table, biggest first (default: 20; 0 = all)")
    g.add_argument("-c", "--no-color", action="store_true", help="plain text output, no colours")
    return ap


def main(argv=None, default_work=None):
    """Command line entry point. default_work: work folder to use when -w is not given (a launcher can set it)."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    signal.signal(signal.SIGINT, on_interrupt)
    kf = None
    if argv and "kinds" in argv[:1]:  # -F names the kinds file for this command
        for i, x in enumerate(argv):
            if x in ("-F", "--profiles-dir") and i + 1 < len(argv):
                kf = argv[i + 1]
    load_kinds(kf)
    ap = build_parser()
    args = ap.parse_args(argv)
    if args.cmd == "kinds":
        if args.add and args.remove:
            ap.error("use -a or -r, not both")
        if args.add or args.remove:
            return edit_kinds(args)
        show_kinds(args.profiles_dir)
        return 0
    if getattr(args, "lines", None) is not None and args.lines < 1:
        ap.error("--lines must be at least 1 (leave it out to fill the console)")
    if min(getattr(args, "pause_folders", 0) or 0, getattr(args, "pause_files", 0) or 0) < 0:
        ap.error("--pause-folders and --pause-files must be 0 (never) or a positive number")
    if not 1 <= (getattr(args, "workers", 1) or 1) <= MAX_WORKERS:
        ap.error(f"--workers must be 1 to {MAX_WORKERS}")
    if getattr(args, "types", 10) < 0:
        ap.error("--types must be 0 (all) or a positive number")
    if getattr(args, "refresh", 0.2) < 0.05:
        ap.error("--refresh must be at least 0.05 seconds")
    if args.work_dir:
        work = Path(args.work_dir)
    elif default_work:
        work = Path(default_work)
    elif (Path.cwd() / "mover.sqlite").exists():
        work = Path.cwd()  # run from a folder that already holds a mover's state: carry on with it
    else:
        work = WORK_HOME / (args.kind or "video")
    args.work_dir = str(work)
    args.kind = args.kind or load_settings(work).get("kind") or "video"
    if args.cmd == "status":
        show_status(work)
        return 0
    if args.cmd == "reset":
        return reset_local(work, args)
    if args.cmd == "verify":
        return run_verify(work, args)

    # Options left out on the command line come from the last analyze/run (saved in the work folder).
    saved = load_settings(work)
    taken = []

    def fallback(opt, given, key):
        if given is not None:
            return given
        if saved.get(key) is not None:
            taken.append(opt)
            return saved[key]
        return None

    if args.cmd in ("analyze", "run"):
        args.source = fallback("-s", args.source, "source")
        args.dest = fallback("-d", args.dest, "dest")
        args.quarantine = fallback("-Q", args.quarantine, "quarantine")
        if not args.source:
            ap.error("no source folder: give -s DIR (nothing is saved yet)")
        if not args.dest:
            ap.error("no destination folder: give -d DIR (nothing is saved yet)")
    args.depth = fallback("-D", args.depth, "depth")
    if args.depth is None:
        args.depth = KINDS[args.kind]["depth"]
    if args.depth < 0:
        ap.error("--depth must be 0 (no limit) or a positive number")
    # for report, -e narrows the file types shown; for run/analyze, -e is shorthand for -P
    explicit_ext = None if args.cmd == "report" else args.ext
    if args.pattern is None and explicit_ext is None and args.cmd != "report" and saved.get("types"):
        explicit_ext = saved["types"]  # the file types the last analyze/run was given with -e
        taken.append("-e")
    if args.pattern is None and explicit_ext is None and "patterns" in saved:
        args.patterns = saved["patterns"]
        taken.append("-P")
    elif args.pattern is None and explicit_ext is None and args.cmd != "report" and KINDS[args.kind]["patterns"]:
        args.patterns = list(KINDS[args.kind]["patterns"])  # this kind's usual file types
    else:
        args.patterns = build_patterns(args.pattern, explicit_ext)
    args.type_patterns = build_patterns(None, args.ext) if args.cmd == "report" else None
    args.from_saved = taken
    if args.cmd == "report":
        return run_report(work, args)

    work.mkdir(parents=True, exist_ok=True)
    lock_fd = lock_or_exit(work / "mover.lock")  # noqa: F841 (held for process life)
    mover = Mover(args)
    try:
        mover.run(set(args.folder) if args.folder else None)
    except KeyboardInterrupt:
        print(f"\nStopped: {STOP_NOTE[0]}. Run the same command again to resume.", flush=True)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
