#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Root setup.py — self-bootstrapping

Adds a venv bootstrap step before running the original setup workflow:
- ensures ./.venv exists (prefers `uv venv --seed` if available, otherwise `python -m venv`)
- ensures pip/setuptools/wheel are installed/updated in ./.venv
- re-execs this script with ./.venv/bin/python
- then proceeds with the existing install/sub-setup orchestration
"""

import os
import sys
import argparse
import platform
import importlib
import subprocess
from pathlib import Path
import time
import re
import shutil
import sysconfig
from datetime import datetime
from threading import Thread, Lock

# ─────────────────────────────────────────────────────────
# VENV BOOTSTRAP (new)
# ─────────────────────────────────────────────────────────

SCRIPTS_DIR = Path(__file__).resolve().parent
VENV_DIR = SCRIPTS_DIR / ".venv"
IS_WINDOWS = os.name == "nt"
REPOSITORY_ONLY_ENV = "SCRIPTS_REPOSITORY_ONLY"

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse root setup options without performing setup work."""
    parser = argparse.ArgumentParser(description="Master setup script for managing project components.")
    parser.add_argument("-R", "--scripts-dir", type=Path, required=False,
                        help="Base directory for the project scripts. Defaults to $SCRIPTS or ~/scripts.")
    parser.add_argument("-D", "--dotfiles-dir", type=Path, required=False,
                        help="Root directory of dotfiles. Defaults to $DOTFILES or ~/dotfiles.")
    parser.add_argument("-B", "--bin-dir", type=Path, required=False,
                        help="Target directory for symlinked executables. Defaults to <scripts-dir>/bin.")
    parser.add_argument(
        "-f", "--force-reinstall", action="store_true", default=False,
        help="Force re-installation even when modules already match the desired install mode.",
    )
    parser.add_argument(
        "-s", "--skip-reinstall", action=argparse.BooleanOptionalAction, default=None,
        help="Skip reinstall when modules already match the desired install mode.",
    )
    parser.add_argument("-p", "--production", action="store_true",
                        help="Install Python modules in production mode (non-editable).")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable detailed output.")
    parser.add_argument("-q", "--quiet", action="store_true", help="Suppress some fallback INFO logs.")
    parser.add_argument("-E", "--no-venv", dest="no_venv", action="store_true",
                        help="(Advanced) Skip venv bootstrap even if not in ./.venv.")
    parser.add_argument(
        "-F", "--fail-fast", action="store_true", default=False,
        help="Halt immediately when modules/setup.py fails (default is to continue and warn).",
    )
    parser.add_argument(
        "-I", "--repair-invalid-aebndl-dists", action="store_true", default=False,
        help="Remove invalid ~*aebndl* pip distribution leftovers from the repo venv before setup continues.",
    )
    parser.add_argument(
        "-U", "--no-update-help", action="store_true", default=False,
        help="Skip the post-install help registry drift check and AI update offer.",
    )
    parser.add_argument(
        "-r", "--repository-only", action="store_true",
        help="Install repository packages and generate local launchers without user or system integration.",
    )
    parser.add_argument(
        "-K", "--skills-dir", type=Path, action="append", default=None,
        help="Skill-link destination (repeatable; normal integration only).",
    )
    args = parser.parse_args(argv)
    if args.force_reinstall and args.skip_reinstall is True:
        parser.error("--force-reinstall conflicts with --skip-reinstall")
    if args.repository_only and args.no_venv:
        parser.error("--repository-only requires the invoked repository's .venv and cannot be combined with --no-venv")
    return args


_BOOTSTRAP_ARGS = parse_args() if __name__ == "__main__" else None

def _which(cmd: str) -> str | None:
    return shutil.which(cmd) if (shutil := __import__("shutil")) else None

def _run_quiet(cmd: list[str]) -> int:
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="ignore")
        return p.returncode
    except Exception:
        return 1

def _ensure_pip_in_venv(py_exe: Path):
    # make sure pip exists, then upgrade basics
    rc = _run_quiet([str(py_exe), "-m", "ensurepip", "--upgrade"])

    # On Termux, ensurepip may not be available, use system pip to bootstrap
    if rc != 0:
        # Try using system pip to install pip into the venv
        _run_quiet([sys.executable, "-m", "pip", "install", "--target",
                   str(py_exe.parent.parent / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"),
                   "pip", "setuptools", "wheel"])

    # Even if ensurepip is a no-op, upgrade tooling
    _run_quiet([str(py_exe), "-m", "pip", "install", "-U", "pip", "setuptools", "wheel"])


def find_invalid_aebndl_dist_leftovers(site_packages_dir: Path) -> list[Path]:
    """Return pip leftover paths that look like broken aebndl distributions."""
    if not site_packages_dir.exists():
        return []
    leftovers: list[Path] = []
    for child in site_packages_dir.iterdir():
        name = child.name.lower()
        if not name.startswith("~"):
            continue
        if "bndl" in name or name in {"~", "~.dist-info"}:
            leftovers.append(child)
    return sorted(leftovers, key=lambda p: p.name.lower())


def _venv_site_packages_candidates() -> list[Path]:
    if IS_WINDOWS:
        return [VENV_DIR / "Lib" / "site-packages"]
    return sorted((VENV_DIR / "lib").glob("python*/site-packages")) if (VENV_DIR / "lib").exists() else []


def report_or_repair_invalid_aebndl_dists(*, repair: bool = False) -> int:
    leftovers: list[Path] = []
    for site_packages in _venv_site_packages_candidates():
        leftovers.extend(find_invalid_aebndl_dist_leftovers(site_packages))
    if not leftovers:
        return 0
    action = "Removing" if repair else "Detected"
    message = f"[BOOTSTRAP] {action} {len(leftovers)} invalid aebndl pip leftover(s)"
    _log_append(message)
    if _is_verbose:
        print(message + ":")
    for path in leftovers:
        _log_append(f"  - {path}")
        if _is_verbose:
            print(f"  - {path}")
        if repair:
            try:
                if path.is_dir():
                    import shutil

                    shutil.rmtree(path)
                else:
                    path.unlink()
            except Exception as exc:
                _log_append(f"    [WARN] Could not remove: {exc}")
                if _is_verbose:
                    print(f"    [WARN] Could not remove: {exc}")
    if not repair:
        guidance = "[BOOTSTRAP] Re-run with --repair-invalid-aebndl-dists to remove these leftovers."
        _log_append(guidance)
        if _is_verbose:
            print(guidance)
    return len(leftovers)

def _venv_python() -> Path:
    return VENV_DIR / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")

def _repository_only_requested(argv: list[str] | None = None) -> bool:
    """Return repository-only mode using the same parser as the full CLI."""
    return parse_args(argv).repository_only


def _sanitize_repository_only_environment() -> None:
    """Remove inherited interpreter and pip destination overrides for this setup run."""
    inherited_pythonpath = os.environ.pop("PYTHONPATH", None)
    if inherited_pythonpath:
        inherited_paths = set()
        for entry in inherited_pythonpath.split(os.pathsep):
            try:
                inherited_paths.add(Path(entry or os.curdir).resolve())
            except (OSError, RuntimeError):
                continue
        if inherited_paths:
            retained_paths = []
            for entry in sys.path:
                try:
                    resolved_entry = Path(entry or os.curdir).resolve()
                except (OSError, RuntimeError):
                    retained_paths.append(entry)
                    continue
                if resolved_entry not in inherited_paths:
                    retained_paths.append(entry)
            sys.path[:] = retained_paths

    for variable in ("PYTHONHOME", "PYTHONUSERBASE", "PIP_TARGET", "PIP_PREFIX", "PIP_USER", "PIP_ROOT"):
        os.environ.pop(variable, None)
    os.environ["PYTHONNOUSERSITE"] = "1"

def _resolve_repository_only_paths(
    repository_root: Path,
    scripts_override: Path | None,
    bin_override: Path | None,
) -> tuple[Path, Path]:
    root = repository_root.resolve()
    scripts_dir = (scripts_override if scripts_override is not None else root).resolve()
    if scripts_dir != root:
        raise ValueError(f"--repository-only requires --scripts-dir to resolve to the invoked repository: {root}")

    bin_dir = (bin_override if bin_override is not None else root / "bin").resolve()
    try:
        relative_bin = bin_dir.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"--repository-only requires --bin-dir inside the invoked repository: {root}") from exc
    if not relative_bin.parts:
        raise ValueError("--repository-only requires --bin-dir to be a subdirectory of the invoked repository")
    return scripts_dir, bin_dir

def _prevalidate_repository_only_invocation(args: argparse.Namespace) -> None:
    """Reject unsafe repository-only targets before venv bootstrap can write files."""
    if not args.repository_only:
        return

    if args.no_venv:
        print("[ERROR] --repository-only requires the invoked repository's .venv; --no-venv is incompatible.", file=sys.stderr)
        raise SystemExit(2)
    try:
        _resolve_repository_only_paths(SCRIPTS_DIR, args.scripts_dir, args.bin_dir)
        expected_venv = SCRIPTS_DIR.resolve() / ".venv"
        if VENV_DIR.resolve() != expected_venv:
            raise ValueError(f"--repository-only requires .venv inside the invoked repository: {expected_venv}")
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        raise SystemExit(2) from exc

def _venv_site_packages_pyver() -> str | None:
    """Return the pythonX.Y version string found in .venv/lib/, or None."""
    lib_dir = VENV_DIR / "lib"
    if not lib_dir.exists():
        return None
    for entry in lib_dir.iterdir():
        if entry.is_dir() and entry.name.startswith("python"):
            return entry.name[len("python"):]
    return None

def _create_venv():
    """Create (or recreate) the venv from scratch."""
    VENV_DIR.mkdir(parents=True, exist_ok=True)
    uv = _which("uv")
    if uv:
        env = os.environ.copy()
        env["UV_LINK_MODE"] = "copy"
        subprocess.check_call([uv, "venv", "--python", sys.executable, "--seed", str(VENV_DIR)], env=env)
    else:
        subprocess.check_call([sys.executable, "-m", "venv", str(VENV_DIR)])
    _ensure_pip_in_venv(_venv_python())

def _recreate_venv():
    """Replace the venv without losing the existing one if creation fails."""
    import shutil as _shutil
    backup = VENV_DIR.with_name(f"{VENV_DIR.name}.replaced.{os.getpid()}")
    VENV_DIR.rename(backup)
    try:
        _create_venv()
    except BaseException:
        _shutil.rmtree(str(VENV_DIR), ignore_errors=True)
        backup.rename(VENV_DIR)
        raise
    _shutil.rmtree(str(backup), ignore_errors=True)

def _bootstrap_venv_if_needed(args: argparse.Namespace | None = None):
    if args is None:
        args = parse_args()

    repository_only = args.repository_only
    if repository_only:
        _sanitize_repository_only_environment()
        _prevalidate_repository_only_invocation(args)

    # A repository-only run must never inherit a caller's bootstrap bypass.
    if repository_only:
        os.environ.pop("SKIP_VENV_BOOTSTRAP", None)
    elif os.environ.get("SKIP_VENV_BOOTSTRAP") == "1":
        return

    # Compare environment identity rather than executable paths: POSIX venv
    # interpreters are commonly symlinks to the system Python executable.
    vpy = _venv_python()
    if vpy.exists() and Path(sys.prefix).resolve() == VENV_DIR.resolve():
        return

    current_ver = f"{sys.version_info.major}.{sys.version_info.minor}"

    if not vpy.exists():
        # Venv doesn't exist — create it
        _create_venv()
    else:
        # Venv exists — check for Python version mismatch (e.g. Termux upgraded 3.12→3.13)
        sp_ver = _venv_site_packages_pyver()
        if sp_ver and sp_ver != current_ver:
            print(f"[BOOTSTRAP] Python version changed ({sp_ver} → {current_ver}). Recreating venv...")
            _recreate_venv()
        else:
            # venv exists and version matches — ensure pip is present
            _ensure_pip_in_venv(vpy)

    # Re-exec this script under the venv python so all downstream pip installs
    # use the venv and never hit system PEP 668.
    if Path(sys.prefix).resolve() != VENV_DIR.resolve():
        os.execv(str(vpy), [str(vpy), *sys.argv])

# Run the bootstrap ASAP (before any pip installs or sub-setups). Script invocations
# parse the authoritative CLI first so help and invalid arguments exit without setup writes.
if _BOOTSTRAP_ARGS is not None:
    _bootstrap_venv_if_needed(_BOOTSTRAP_ARGS)

# From this point on, we are guaranteed to be running under ./.venv/bin/python

# ─────────────────────────────────────────────────────────
# Bootstrap tomllib/tomli for TOML parsing
# ─────────────────────────────────────────────────────────
try:
    import tomllib  # Py3.11+
except Exception:
    try:
        import tomli as tomllib  # Py<=3.10
    except Exception:
        print("[ERROR] 'tomli' (for TOML parsing) is not installed.", file=sys.stderr)
        print("[ERROR] Please install it:  pip install tomli", file=sys.stderr)
        sys.exit(1)

# ─────────────────────────────────────────────────────────
# Paths & global log
# ─────────────────────────────────────────────────────────
MODULES_DIR = SCRIPTS_DIR / "modules"
STANDARD_UI_SETUP_DIR = MODULES_DIR / "standard_ui"
PYTHON_SETUP_DIR = MODULES_DIR / "python_setup"
SCRIPTS_SETUP_PACKAGE_DIR = SCRIPTS_DIR / "scripts_setup"

ERROR_LOG = SCRIPTS_DIR / "setup_errors.log"
GLOBAL_LOG = SCRIPTS_DIR / "setup_log.log"

def _log_init():
    try:
        GLOBAL_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(GLOBAL_LOG, "w", encoding="utf-8") as f:
            f.write(f"=== setup.py run @ {datetime.now().isoformat()} ===\n")
    except Exception:
        pass

def _log_append(text: str):
    try:
        with open(GLOBAL_LOG, "a", encoding="utf-8") as f:
            f.write(text)
            if not text.endswith("\n"):
                f.write("\n")
    except Exception:
        pass

# ─────────────────────────────────────────────────────────
# Fallback UI + ASCII/Unicode handling
# ─────────────────────────────────────────────────────────
_is_verbose = ("--verbose" in sys.argv) or ("-v" in sys.argv)
_setup_started_at = time.time()
_active_group = None


def _supports_color() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    return bool(getattr(sys.stdout, "isatty", lambda: False)())


def _color(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _supports_color() else text


def _format_elapsed(seconds: float) -> str:
    return f"{seconds:.2f}s"


class CompactGroup:
    """Two-line non-verbose group renderer with optional per-module accounting."""

    def __init__(self, title: str, total: int | None = None, *, modules: bool = False):
        self.title = title
        self.total = total
        self.modules = modules
        self.started = 0.0
        self.states: dict[str, str] = {}
        self.failures: list[str] = []
        self.summary_fields: list[tuple[str, str | None]] = []
        self._line_open = False

    def __enter__(self):
        global _active_group
        self.started = time.time()
        _active_group = self
        count = f" ({self.total} items)" if self.total is not None else ""
        print(_color(f"{self.title}{count}", "1;36"))
        self.progress("starting")
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        global _active_group
        if exc_value is not None:
            self.failures.append(str(exc_value))
        self.finish()
        _active_group = None
        return False

    def progress(self, item: str) -> None:
        line = f"  Processing: {item}"
        print(f"\r\033[2K{line}", end="", flush=True)
        self._line_open = True

    def observe_status(self, label: str, state: str | None, detail: str | None) -> None:
        if not self.modules:
            if state == "fail":
                self.failures.append(label)
            self.progress(label)

    def observe_child_line(self, line: str) -> None:
        if not self.modules:
            return
        plain = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
        found = re.search(r"Found\s+(\d+)\s+module\(s\)\s+to process", plain)
        if found:
            self.total = int(found.group(1))
            return
        match = re.match(r"^\[[^\]]+\]\s+([^:]+):\s+(.*)$", plain)
        if not match:
            return
        name, detail = match.groups()
        if name in {"ERROR", "WARNING", "SUCCESS", "INFO"}:
            return
        lowered = detail.lower()
        if "install failed" in lowered or "failure" in lowered:
            state = "failed"
        elif "installed" in lowered and "requirements" not in lowered:
            state = "installed"
        elif any(word in lowered for word in ("skip", "ignored", "not a directory", "no installer", "runtime ready")):
            state = "skipped"
        else:
            self.progress(name)
            return
        self.states[name] = state
        if state == "failed" and name not in self.failures:
            self.failures.append(name)
        self.progress(name)

    def mark_result(self, item: str, state: str) -> None:
        self.states[item] = state
        if state == "failed" and item not in self.failures:
            self.failures.append(item)
        self.progress(item)

    def add_summary_field(self, text: str, color: str | None = None) -> None:
        self.summary_fields.append((text, color))

    def end_progress_line(self) -> None:
        if self._line_open:
            print()
            self._line_open = False

    def finish(self) -> None:
        delta = time.time() - self.started
        total_delta = time.time() - _setup_started_at
        total = self.total if self.total is not None else max(len(self.states), 1)
        failed = sum(state == "failed" for state in self.states.values())
        done = max(total - failed, 0) if self.modules else (0 if self.failures else total)
        icon = "X" if self.failures or failed else ("OK" if _ASCII_UI else "✓")
        status_text = f"{icon} {done}/{total} processed"
        style = "1;31" if self.failures or failed else "1;32"
        fields = [_color(status_text, style)]
        if self.modules:
            installed = sum(state == "installed" for state in self.states.values())
            skipped = sum(state == "skipped" for state in self.states.values())
            fields.extend([_color(f"{installed} installed", "1;32"), _color(f"{skipped} skipped", "1;33"), f"{total} total"])
        fields.extend(_color(text, color) if color else text for text, color in self.summary_fields)
        final = f"[{_format_elapsed(total_delta)}][{_format_elapsed(delta)}] " + ", ".join(fields)
        print(f"\r\033[2K{final}")
        for failure in self.failures[:3]:
            print(_color(f"    - {failure}", "31"))
        if len(self.failures) > 3:
            print(_color("    - ...", "31"))


def setup_group(title: str, total: int | None = None, *, modules: bool = False):
    if _is_verbose:
        return sui_section(title, level="major")
    return CompactGroup(title, total, modules=modules)

def _needs_ascii_ui() -> bool:
    if os.environ.get("FORCE_ASCII_UI") == "1":
        return True
    enc = (getattr(sys.stdout, "encoding", "") or "").upper()
    return os.name == "nt" and "UTF-8" not in enc

_ASCII_UI = _needs_ascii_ui()

def _fb_log(level: str, message: str):
    msg = f"[{level}] {message}"
    print(msg)
    _log_append(msg)

def _fb_log_info(message: str):
    if _is_verbose:
        _fb_log("INFO", message)

def _fb_log_success(message: str): _fb_log("SUCCESS", message)
def _fb_log_warning(message: str): _fb_log("WARNING", message)
def _fb_log_error(message: str): _fb_log("ERROR", message)

class _FBSection:
    def __init__(self, title: str):
        self.title = title
        self._start = None
    def __enter__(self):
        self._start = time.time()
        banner = f"---- {self.title} - START ----" if _ASCII_UI else f"──── {self.title} - START ────"
        if _is_verbose:
            print("\n" + banner)
        _log_append(banner)
        return self
    def __exit__(self, exc_type, exc_val, exc_tb):
        elapsed = time.time() - (self._start or time.time())
        banner = f"---- {self.title} - END (Elapsed: {elapsed:.2f}s) ----" if _ASCII_UI else f"──── {self.title} - END (Elapsed: {elapsed:.2f}s) ────"
        if _is_verbose:
            print(banner)
        _log_append(banner)

def _fb_status_line(label: str, state: str | None = None, detail: str | None = None):
    prefix = {"unchanged": "-", "ok": "OK", "warn": "!", "fail": "X"} if _ASCII_UI else \
             {"unchanged": "•", "ok": "OK", "warn": "!", "fail": "X"}
    lead = prefix.get(state or "", prefix["unchanged"])
    tail = f" — {detail}" if (detail and not _ASCII_UI) else (f" - {detail}" if detail else "")
    line = f"[{lead}] {label}{tail}"
    print(line)
    _log_append(line)

# defaults (may be overridden by standard_ui)
def init_timer():
    return None


def print_global_elapsed():
    return None


log_info, log_success, log_warning, log_error = _fb_log_info, _fb_log_success, _fb_log_warning, _fb_log_error
_section_impl = _FBSection
_status_impl = _fb_status_line

try:
    if not _ASCII_UI:
        try:
            import standard_ui.standard_ui as _sui
        except ModuleNotFoundError:
            import standard_ui as _sui
        init_timer           = getattr(_sui, "init_timer", init_timer)
        print_global_elapsed = getattr(_sui, "print_global_elapsed", print_global_elapsed)
        log_info             = getattr(_sui, "log_info", log_info)
        log_success          = getattr(_sui, "log_success", log_success)
        log_warning          = getattr(_sui, "log_warning", log_warning)
        log_error            = getattr(_sui, "log_error", log_error)
        _section_impl        = getattr(_sui, "section", _section_impl)
        _status_impl         = getattr(_sui, "status_line", _status_impl)
    else:
        if _is_verbose:
            print("[WARNING] Non-UTF-8 console detected; using ASCII UI.")
            _log_append("[WARNING] Non-UTF-8 console detected; using ASCII UI.")
except Exception:
    if _is_verbose:
        _fb_log_warning("standard_ui not available. Using fallback logging.")


_raw_log_info = log_info
_raw_log_success = log_success
_raw_log_warning = log_warning
_raw_log_error = log_error


def log_info(message: str):
    _log_append(f"[INFO] {message}")
    if _is_verbose:
        _raw_log_info(message)


def log_success(message: str):
    _log_append(f"[SUCCESS] {message}")
    if _is_verbose or _active_group is None:
        _raw_log_success(message)
    elif _active_group is not None:
        _active_group.progress(message)


def log_warning(message: str):
    _log_append(f"[WARNING] {message}")
    if _is_verbose or _active_group is None:
        _raw_log_warning(message)
    elif _active_group is not None:
        _active_group.progress(message)


def log_error(message: str):
    _log_append(f"[ERROR] {message}")
    if _is_verbose or _active_group is None:
        _raw_log_error(message)
    elif _active_group is not None:
        if message not in _active_group.failures:
            _active_group.failures.append(message)
        _active_group.progress(message)


def sui_section(title: str, **kwargs):
    """Context-manager wrapper: tolerate unknown kwargs (e.g. level=...). Also logs to GLOBAL_LOG."""
    try:
        ctx = _section_impl(title, **kwargs)
    except TypeError:
        ctx = _section_impl(title)
    return ctx

def status_line(label: str, state: str | None = None, detail: str | None = None):
    """Wrapper for status_line — safely supports 1/2/3-arg variants, and logs to GLOBAL_LOG."""
    impl = _status_impl
    prefix_map = {"unchanged": "-", "ok": "OK", "warn": "!", "fail": "X"} if _ASCII_UI else \
                 {"unchanged": "•", "ok": "OK", "warn": "!", "fail": "X"}
    line_for_log = f"[{prefix_map.get(state or '', prefix_map['unchanged'])}] {label}"
    if detail:
        line_for_log += (" - " if _ASCII_UI else " — ") + detail
    _log_append(line_for_log)

    if not _is_verbose and _active_group is not None:
        _active_group.observe_status(label, state, detail)
        return None

    if impl is _fb_status_line:
        return impl(label, state, detail)
    try:
        return impl(label, state, detail)
    except TypeError:
        pass
    try:
        return impl(label, state)
    except TypeError:
        pass
    try:
        return impl(line_for_log)
    except TypeError:
        return _fb_status_line(label, state, detail)

def _try_reload_standard_ui_globally():
    """If standard_ui gets installed during this run, adopt its functions."""
    global init_timer, print_global_elapsed, _raw_log_info, _raw_log_success, _raw_log_warning, _raw_log_error, _section_impl, _status_impl
    try:
        importlib.invalidate_caches()
        try:
            import standard_ui.standard_ui as _sui2
        except ModuleNotFoundError:
            import standard_ui as _sui2
        init_timer           = getattr(_sui2, "init_timer", init_timer)
        print_global_elapsed = getattr(_sui2, "print_global_elapsed", print_global_elapsed)
        _raw_log_info        = getattr(_sui2, "log_info", _raw_log_info)
        _raw_log_success     = getattr(_sui2, "log_success", _raw_log_success)
        _raw_log_warning     = getattr(_sui2, "log_warning", _raw_log_warning)
        _raw_log_error       = getattr(_sui2, "log_error", _raw_log_error)
        _section_impl        = getattr(_sui2, "section", _section_impl)
        _status_impl         = getattr(_sui2, "status_line", _status_impl)
        log_success("Switched to standard_ui logging dynamically.")
    except Exception as e:
        log_warning(f"standard_ui installed but could not switch logging: {type(e).__name__}: {e}")

errors: list[str] = []
warnings: list[str] = []

def _append_unique(bucket: list[str], item: str):
    if item not in bucket:
        bucket.append(item)

def write_error_log_detail(title: str, proc: subprocess.CompletedProcess | None, stdout: str = "", stderr: str = ""):
    msg_lines = [f"=== {title} ==="]
    if proc is not None:
        msg_lines += [
            f"Return code: {proc.returncode}",
            "--- STDOUT ---",
            proc.stdout or "<none>",
            "--- STDERR ---",
            proc.stderr or "<none>",
            "",
        ]
    else:
        msg_lines += ["--- STDOUT ---", stdout or "<none>", "--- STDERR ---", stderr or "<none>", ""]
    _log_append("\n".join(msg_lines))

# ─────────────────────────────────────────────────────────
# Child process runner with stall detection
# ─────────────────────────────────────────────────────────
STALL_NOTICE_AFTER = int(os.environ.get("SETUP_STALL_NOTICE_SEC", "30"))
STALL_AUTO_CONFIRM_AFTER = int(os.environ.get("SETUP_STALL_AUTOCONFIRM_SEC", "45"))
AUTO_CONFIRM = os.environ.get("SETUP_AUTO_CONFIRM", "1") not in ("0", "false", "False")

def _popen_stream_and_log(cmd, cwd=None, env=None, tag: str = ""):
    if env is None:
        env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")

    header = f"=== RUN {tag or 'subprocess'}: {' '.join(cmd)} ==="
    _log_append(header)

    proc = subprocess.Popen(
        cmd, cwd=cwd, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        stdin=subprocess.PIPE,
        text=True, encoding="utf-8", errors="ignore", bufsize=1
    )

    last_out = time.time()
    out_lock = Lock()
    collected_lines: list[str] = []
    notice_printed = False
    autoyes_sent = False

    def reader():
        nonlocal last_out
        try:
            for line in iter(proc.stdout.readline, ""):
                with out_lock:
                    collected_lines.append(line)
                    last_out = time.time()
                _log_append(line.rstrip("\n"))
                if _is_verbose:
                    try:
                        sys.stdout.write(line)
                    except Exception:
                        pass
                elif _active_group is not None:
                    _active_group.observe_child_line(line)
        finally:
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:
                pass

    t = Thread(target=reader, daemon=True)
    t.start()

    try:
        while True:
            rc = proc.poll()
            now = time.time()
            silent_for = now - last_out

            if rc is None and not notice_printed and silent_for >= STALL_NOTICE_AFTER:
                hint = (
                    "\n[HINT] No output from child process for a while. "
                    "If you're on PowerShell, a hidden confirmation prompt may be waiting (Y/N).\n"
                    "      We'll try to auto-confirm shortly. To disable this behavior, set SETUP_AUTO_CONFIRM=0.\n"
                )
                _log_append(hint.rstrip("\n"))
                if _is_verbose:
                    print(hint, end="")
                elif _active_group is not None:
                    _active_group.progress("waiting for child output")
                notice_printed = True

            if (
                rc is None
                and os.name == "nt"
                and AUTO_CONFIRM
                and not autoyes_sent
                and silent_for >= STALL_AUTO_CONFIRM_AFTER
            ):
                try:
                    msg = "[ACTION] Auto-sending 'Y<Enter>' to child process (Windows stall heuristic)."
                    _log_append(msg)
                    if _is_verbose:
                        print(msg)
                    elif _active_group is not None:
                        _active_group.progress("confirming stalled child prompt")
                    proc.stdin.write("Y\n")
                    proc.stdin.flush()
                    autoyes_sent = True
                except Exception as e:
                    _log_append(f"[WARN] Failed to auto-send input: {e}")
                    autoyes_sent = True

            if rc is not None:
                break
            time.sleep(0.25)
    except KeyboardInterrupt:
        proc.kill()
        rc = proc.wait()
    finally:
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        t.join(timeout=5)

    footer = f"=== END {tag or 'subprocess'} (rc={rc}) ==="
    _log_append(footer)
    return rc, "".join(collected_lines), ""  # stderr merged into stdout

# ─────────────────────────────────────────────────────────
# Install helper — check editable vs normal current state and install
# ─────────────────────────────────────────────────────────
def _get_pkg_name_from_source(module_dir: Path, verbose: bool) -> str:
    pyproject_file = module_dir / "pyproject.toml"
    setup_file = module_dir / "setup.py"
    fallback = module_dir.name
    if pyproject_file.is_file():
        try:
            with open(pyproject_file, "rb") as f:
                data = tomllib.load(f)
            if "project" in data and "name" in data["project"]:
                return data["project"]["name"]
            if "tool" in data and "poetry" in data["tool"] and "name" in data["tool"]["poetry"]:
                return data["tool"]["poetry"]["name"]
        except Exception as e:
            if verbose:
                log_warning(f"[{fallback}] pyproject.toml parse problem: {type(e).__name__}: {e}")
    if setup_file.is_file():
        try:
            text = setup_file.read_text(encoding="utf-8", errors="ignore")
            match = re.search(r"\bname\s*=\s*['\"]([^'\"]+)['\"]", text)
            if match:
                return match.group(1)
        except Exception as e:
            if verbose:
                log_warning(f"[{fallback}] setup.py parse problem: {type(e).__name__}: {e}")
    return fallback

def _get_source_version(module_dir: Path, verbose: bool) -> tuple[int, int, int] | None:
    """Read MAJOR.MINOR.PATCH from pyproject.toml or setup.py."""
    pyproject_file = module_dir / "pyproject.toml"
    setup_file = module_dir / "setup.py"

    def _parse_version(raw: str) -> tuple[int, int, int] | None:
        core = raw.strip().split("+", 1)[0].split("-", 1)[0]
        parts = core.split(".")
        if len(parts) >= 3:
            return int(parts[0]), int(parts[1]), int(parts[2])
        if len(parts) == 2:
            return int(parts[0]), int(parts[1]), 0
        if len(parts) == 1 and parts[0]:
            return int(parts[0]), 0, 0
        return None

    if pyproject_file.is_file():
        try:
            with open(pyproject_file, "rb") as f:
                data = tomllib.load(f)
            raw = data.get("project", {}).get("version", "")
            parsed = _parse_version(raw)
            if parsed is not None:
                return parsed
        except Exception as e:
            if verbose:
                log_warning(f"[{module_dir.name}] pyproject.toml version parse error: {e}")

    if setup_file.is_file():
        try:
            text = setup_file.read_text(encoding="utf-8", errors="ignore")
            match = re.search(r"\bversion\s*=\s*['\"]([^'\"]+)['\"]", text)
            if match:
                return _parse_version(match.group(1))
        except Exception as e:
            if verbose:
                log_warning(f"[{module_dir.name}] setup.py version parse error: {e}")
    return None


def _format_version_tuple(version: tuple[int, int, int] | None) -> str | None:
    if version is None:
        return None
    return ".".join(str(part) for part in version)


def _normalize_dist_token(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def _remove_stale_metadata_path(path: Path, *, verbose: bool) -> bool:
    try:
        shutil.rmtree(path) if path.is_dir() else path.unlink()
        if verbose:
            log_info(f"Removed stale editable metadata: {path}")
        return True
    except FileNotFoundError:
        return False
    except Exception as exc:
        if verbose:
            log_warning(f"Could not remove stale editable metadata {path}: {exc}")
        return False


def _prune_stale_editable_metadata(pkg_name: str, keep_version: str | None, verbose: bool) -> int:
    """Remove old editable metadata so metadata.version(pkg_name) resolves to the installed version."""
    if not keep_version:
        return 0

    normalized_pkg = _normalize_dist_token(pkg_name)
    keep_finder_marker = "_" + keep_version.replace(".", "_").replace("-", "_") + "_finder_py"
    removed = 0
    site_roots = {
        path.resolve()
        for raw in (sysconfig.get_path("purelib"), sysconfig.get_path("platlib"))
        for path in ([Path(raw)] if raw else [])
        if path.exists()
    }
    site_roots.update(path.resolve() for path in _venv_site_packages_candidates() if path.exists())

    for site_packages in site_roots:
        patterns = ("*.dist-info", "__editable__.*.pth", "__editable__*_finder.py")
        for path in (candidate for pattern in patterns for candidate in site_packages.glob(pattern)):
            normalized_name = _normalize_dist_token(path.name)
            if normalized_pkg not in normalized_name or keep_version in path.name or keep_finder_marker in normalized_name:
                continue
            removed += int(_remove_stale_metadata_path(path, verbose=verbose))

    if removed:
        _log_append(f"[OK] Removed {removed} stale editable metadata file(s) for {pkg_name}")
    return removed


def _get_installed_version(module_dir: Path, verbose: bool) -> tuple[int, int, int] | None:
    """Read the installed version via importlib.metadata or pip show."""
    pkg = _get_pkg_name_from_source(module_dir, verbose)
    try:
        import importlib.metadata as _im
        raw = _im.version(pkg)
        parts = raw.split(".")
        if len(parts) >= 3:
            return int(parts[0]), int(parts[1]), int(parts[2])
        if len(parts) == 2:
            return int(parts[0]), int(parts[1]), 0
        if len(parts) == 1 and parts[0]:
            return int(parts[0]), 0, 0
    except Exception:
        pass
    # Fallback: pip show
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "show", pkg],
            capture_output=True, text=True, check=False, encoding="utf-8", errors="ignore"
        )
        for line in result.stdout.splitlines():
            if line.lower().startswith("version:"):
                raw = line.split(":", 1)[1].strip()
                parts = raw.split(".")
                if len(parts) >= 3:
                    return int(parts[0]), int(parts[1]), int(parts[2])
    except Exception as e:
        if verbose:
            log_warning(f"[{pkg}] installed version check error: {e}")
    return None


def _check_version_action(module_dir: Path, verbose: bool) -> str:
    """
    Compare source vs installed version and return the required action.

    Returns one of:
      "reinstall_full"  — MAJOR changed: entry points changed, must recreate .cmd files.
                          Action: pip uninstall + pip install -e .
      "reinstall_soft"  — MINOR changed: deps/metadata changed, .cmd files stay valid.
                          Action: pip install -e .
      "skip"            — PATCH only or equal: editable install already up to date.
                          Action: nothing needed.
      "unknown"         — Cannot determine versions; caller decides.
    """
    src = _get_source_version(module_dir, verbose)
    installed = _get_installed_version(module_dir, verbose)

    if src is None or installed is None:
        return "unknown"

    src_major, src_minor, _ = src
    ins_major, ins_minor, _ = installed

    if src_major > ins_major:
        # Entry points likely changed → must regenerate .cmd files
        return "reinstall_full"
    if src_minor > ins_minor:
        # Only deps/metadata changed → reinstall without .cmd recreation
        return "reinstall_soft"
    # Patch-only or equal → editable install picks up source changes automatically
    return "skip"


def _expected_import_modules(module_dir: Path, pkg_name: str) -> list[str]:
    """Infer top-level Python module name(s) expected to be importable for module_dir."""
    if (module_dir / "__init__.py").is_file():
        pyproject_file = module_dir / "pyproject.toml"
        if pyproject_file.is_file():
            try:
                with open(pyproject_file, "rb") as f:
                    data = tomllib.load(f)
                setuptools_config = data.get("tool", {}).get("setuptools", {})
                package_dir = setuptools_config.get("package-dir", {})
                root_packages = [
                    name
                    for name in setuptools_config.get("packages", [])
                    if package_dir.get(name) == "."
                ]
                if root_packages:
                    return root_packages
            except Exception:
                pass
        return [pkg_name.replace("-", "_")]
    candidates: list[str] = []
    src_dir = module_dir / "src"
    search_root = src_dir if src_dir.is_dir() else module_dir
    excluded = {"tests", "test", "docs", "build", "dist", "__pycache__"}
    for child in sorted(search_root.iterdir()):
        if not child.is_dir() or child.name in excluded or child.name.endswith(".egg-info") or child.name.startswith("."):
            continue
        if (child / "__init__.py").is_file():
            candidates.append(child.name)
    return candidates or [pkg_name.replace("-", "_")]


def _is_package_importable(module_dir: Path, verbose: bool) -> bool:
    """Verify the installed distribution is actually importable in an isolated interpreter."""
    pkg = _get_pkg_name_from_source(module_dir, verbose)
    modules = _expected_import_modules(module_dir, pkg)
    code = (
        "import importlib, sys\n"
        "failed = []\n"
        "for m in sys.argv[1:]:\n"
        "    try:\n"
        "        importlib.import_module(m)\n"
        "    except Exception:\n"
        "        failed.append(m)\n"
        "sys.exit(1 if failed else 0)\n"
    )
    try:
        res = subprocess.run(
            [sys.executable, "-I", "-c", code, *modules],
            capture_output=True,
            text=True,
            check=False,
            encoding="utf-8",
            errors="ignore",
        )
        return res.returncode == 0
    except Exception:
        return True


def _get_current_install_mode(module_dir: Path, verbose: bool) -> str | None:
    pkg = _get_pkg_name_from_source(module_dir, verbose)
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "show", pkg],
            capture_output=True, text=True, check=False, encoding="utf-8", errors="ignore"
        )
        if result.returncode != 0:
            return None
        editable_here = False
        for line in result.stdout.splitlines():
            if line.lower().startswith("editable project location:"):
                loc = line.split(":", 1)[1].strip()
                if loc and loc.lower() != "none":
                    try:
                        if Path(loc).resolve() == module_dir.resolve():
                            editable_here = True
                    except Exception:
                        pass
                break
        return "editable" if editable_here else "normal"
    except Exception as e:
        if verbose:
            log_warning(f"pip show error for '{pkg}': {type(e).__name__}: {e}")
        return None

def ensure_module_installed(module_display_name: str, install_path: Path,
                            skip_reinstall: bool, editable: bool, verbose: bool,
                            soft_fail: bool = False):
    try:
        from scripts_setup.transferred_modules import is_transferred_module_dir
        from scripts_setup.shared_packages import is_shared_module_dir
        if is_shared_module_dir(install_path):
            status_line(
                f"{module_display_name}: installed from shared distribution — source skipped",
                "unchanged",
                "shared package",
            )
            return
        if is_transferred_module_dir(install_path):
            status_line(
                f"{module_display_name}: transferred to llm-agent-toolkit — skipped",
                "unchanged",
                "skip",
            )
            return
    except ImportError:
        pass
    desired_mode = "editable" if editable else "normal"

    # Version-aware skip / reinstall decision (MODULE_STANDARDS.md §1)
    if skip_reinstall:
        version_action = _check_version_action(install_path, verbose)
        if version_action == "skip":
            # Patch-only: editable install already has the latest source, unless import is broken
            current_mode = _get_current_install_mode(install_path, verbose)
            if current_mode == desired_mode:
                if _is_package_importable(install_path, verbose):
                    status_line(f"{module_display_name}: already installed ({current_mode})", "unchanged", "skip")
                    if module_display_name == "standard_ui":
                        _try_reload_standard_ui_globally()
                    return
                status_line(f"{module_display_name}: broken installation detected — reinstalling", "warn")
        elif version_action == "reinstall_full":
            # MAJOR version bump: entry points changed → uninstall first to recreate .cmd files
            pkg = _get_pkg_name_from_source(install_path, verbose)
            status_line(f"{module_display_name}: MAJOR version bump — uninstalling to regenerate .cmd", "warn")
            _run_quiet([sys.executable, "-m", "pip", "uninstall", "-y", pkg])
        elif version_action == "reinstall_soft":
            # MINOR version bump: deps/metadata changed → reinstall (keep .cmd files)
            status_line(f"{module_display_name}: MINOR version bump — reinstalling", "warn")
        # "unknown": fall through to normal install
    else:
        current_mode = _get_current_install_mode(install_path, verbose) if skip_reinstall else None
        if skip_reinstall and current_mode == desired_mode:
            status_line(f"{module_display_name}: already installed ({current_mode})", "unchanged", "skip")
            if module_display_name == "standard_ui":
                _try_reload_standard_ui_globally()
            return

    install_cmd = [sys.executable, "-m", "pip", "install"]
    if not verbose:
        install_cmd.extend(["-q", "--no-input", "--disable-pip-version-check"])
    if editable:
        install_cmd.append("-e")
    install_cmd.append(str(install_path.resolve()))
    rc, out, err = _popen_stream_and_log(install_cmd, cwd=None, tag=f"pip-install:{module_display_name}")
    if rc == 0:
        pkg = _get_pkg_name_from_source(install_path, verbose)
        source_version = _format_version_tuple(_get_source_version(install_path, verbose))
        _prune_stale_editable_metadata(pkg, source_version, verbose)
        status_line(f"{module_display_name}: installed", "ok", "editable" if editable else "normal")
        if module_display_name == "standard_ui":
            _try_reload_standard_ui_globally()
    else:
        write_error_log_detail(f"Install {module_display_name}", None, out, err)
        if soft_fail:
            status_line(f"{module_display_name}: install failed; continuing", "warn", f"see {ERROR_LOG}")
            _append_unique(warnings, f"Installation of {module_display_name} failed (rc: {rc})")
        else:
            status_line(f"{module_display_name}: install failed", "fail", f"see {ERROR_LOG}")
            _append_unique(errors, f"Installation of {module_display_name} failed (rc: {rc})")

# ─────────────────────────────────────────────────────────
# Sub-setup runner
# ─────────────────────────────────────────────────────────
def run_setup(script_path: Path, *args, soft_fail_modules: bool = False):
    resolved = script_path.resolve()
    if not resolved.exists():
        msg = f"Missing setup script: {resolved.name} at {resolved}"
        log_warning(msg + "; skipping.")
        _log_append("WARN: " + msg)
        _append_unique(warnings, msg)
        if not _is_verbose and _active_group is not None:
            _active_group.mark_result(resolved.name, "failed")
        return

    cmd = [sys.executable, str(resolved), *args]

    env = os.environ.copy()
    python_path_parts = [str(SCRIPTS_DIR.resolve()), str((SCRIPTS_DIR / "modules").resolve())]
    env["PYTHONPATH"] = os.pathsep.join(list(dict.fromkeys(p for p in python_path_parts if p)))
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONNOUSERSITE"] = "1"

    rc, out, _ = _popen_stream_and_log(cmd, env=env, tag=f"sub-setup:{resolved.name}")

    if rc == 0:
        status_line(f"{resolved.name} completed.", "ok")
    else:
        failed = re.findall(r"FAILED_MODULE:\s*([A-Za-z0-9_.\-]+)", out or "")
        hint = f"failed (rc: {rc})"
        if failed:
            hint = f"failed for {', '.join(sorted(set(failed)))} (rc: {rc})"
        if soft_fail_modules:
            status_line(f"{resolved.name} {hint}; continuing", "warn", f"see {ERROR_LOG}")
            _append_unique(warnings, f"{resolved.name} {hint}")
        else:
            status_line(f"{resolved.name} {hint}", "fail", f"see {ERROR_LOG}")
            _append_unique(errors, f"{resolved.name} {hint}")
        if not _is_verbose and _active_group is not None and _active_group.modules and not failed:
            _active_group.mark_result(resolved.name, "failed")
        write_error_log_detail(f"Setup {resolved.name}", None, out, "")

# ─────────────────────────────────────────────────────────
# Post-install help registry drift check
# ─────────────────────────────────────────────────────────

def _offer_registry_update_via_ai(drift: dict, build_prompt) -> None:
    import shutil as _shutil
    ai_tools = []
    if _shutil.which("claude"):
        ai_tools.append(("Claude Code", "claude"))
    if _shutil.which("codex"):
        ai_tools.append(("Codex", "codex"))

    if not ai_tools:
        log_warning("Neither 'claude' nor 'codex' found on PATH. Update registry manually with: scripts-help")
        return

    print()
    print("  An AI assistant can update the help registry automatically.")
    print("  Options:\n")
    for i, (label, _) in enumerate(ai_tools, 1):
        print(f"    {i}. Launch {label}")
    print(f"    {len(ai_tools) + 1}. Skip — I'll update the registry later")

    while True:
        try:
            raw = input(f"\n  [1-{len(ai_tools) + 1}] > ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        try:
            choice = int(raw)
        except ValueError:
            continue
        if 1 <= choice <= len(ai_tools):
            cmd = ai_tools[choice - 1][1]
            prompt = build_prompt(drift)
            log_info(f"Launching {cmd} with registry update instructions...")
            try:
                os.chdir(str(SCRIPTS_DIR))
                subprocess.run([cmd, prompt])
            except Exception as exc:
                log_warning(f"Failed to launch {cmd}: {exc}")
            return
        if choice == len(ai_tools) + 1:
            return


def _help_update_counts(drift: dict, registered_items: list[dict]) -> tuple[int, int, int, int]:
    registered_paths = {item["path"] for item in registered_items}
    known_paths = registered_paths | set(drift["new"])
    readme_issues = [item for item in drift.get("readme", []) if item["issue"] != "missing"]
    update_paths = (
        {item["path"] for item in readme_issues}
        | set(drift["new"])
        | {item["path"] for item in drift["stale"]}
        | {item["path"] for item in drift["deleted"]}
    )
    module_total = sum(path.startswith("modules/") for path in known_paths)
    script_total = sum(path.startswith("pyscripts/") for path in known_paths)
    module_updates = sum(path.startswith("modules/") for path in update_paths)
    script_updates = sum(path.startswith("pyscripts/") for path in update_paths)
    return module_updates, module_total, script_updates, script_total


def _run_post_install_drift_check(no_update_help: bool) -> None:
    if no_update_help:
        status_line("Help registry drift check skipped (--no-update-help)", "unchanged")
        return
    try:
        import importlib as _il
        _il.invalidate_caches()
        # Ensure the module directory is importable even before pip installs it
        _sh_path = str(MODULES_DIR / "scripts_help")
        if _sh_path not in sys.path:
            sys.path.insert(0, _sh_path)
        from scripts_help.cli import _build_update_prompt, _collect_registered_items, collect_drift  # type: ignore
    except ImportError:
        status_line("scripts_help not installed; skipping drift check", "unchanged")
        return
    except Exception as exc:
        log_warning(f"Help registry import failed: {exc}")
        return

    try:
        drift = collect_drift()
    except Exception as exc:
        log_warning(f"Help registry drift check failed: {exc}")
        return

    readme_issues = [r for r in drift.get("readme", []) if r["issue"] != "missing"]
    has_registry_drift = bool(drift["new"] or drift["stale"] or drift["deleted"])
    has_readme_drift   = bool(readme_issues)
    module_updates, module_total, script_updates, script_total = _help_update_counts(drift, _collect_registered_items())
    help_counts = f"modules {module_updates}/{module_total} need help updates, scripts {script_updates}/{script_total} need help updates"
    log_info(f"Help sync: {help_counts}")
    if not _is_verbose and _active_group is not None:
        _active_group.add_summary_field(
            f"modules {module_updates}/{module_total} help updates",
            "1;31" if module_updates else "1;32",
        )
        _active_group.add_summary_field(
            f"scripts {script_updates}/{script_total} help updates",
            "1;31" if script_updates else "1;32",
        )

    if not has_registry_drift and not has_readme_drift:
        status_line("Help registry and READMEs are up to date", "ok")
        return

    if has_registry_drift:
        parts = []
        if drift["new"]:
            parts.append(f"{len(drift['new'])} new")
        if drift["stale"]:
            parts.append(f"{len(drift['stale'])} stale")
        if drift["deleted"]:
            parts.append(f"{len(drift['deleted'])} deleted")
        log_warning(f"Registry drift: {', '.join(parts)}")

    if has_readme_drift:
        rd: dict[str, int] = {}
        for r in readme_issues:
            rd[r["issue"]] = rd.get(r["issue"], 0) + 1
        readme_summary = ", ".join(f"{v} {k.replace('_', ' ')}" for k, v in rd.items())
        log_warning(f"README drift: {readme_summary}")

    missing_count = sum(1 for r in drift.get("readme", []) if r["issue"] == "missing")
    if missing_count:
        log_info(f"  ({missing_count} programs have no README yet — run: scripts-help sync -r)")

    if not _is_verbose and _active_group is not None:
        _active_group.end_progress_line()
    _offer_registry_update_via_ai(drift, _build_update_prompt)


def _resolve_setup_directories(args: argparse.Namespace) -> tuple[Path, Path, Path]:
    """Resolve setup source and output paths, confining repository-only work to this checkout."""
    env_scripts = os.environ.get("SCRIPTS", "").strip()
    env_dotfiles = os.environ.get("DOTFILES", "").strip()

    if args.repository_only:
        scripts_dir, bin_dir = _resolve_repository_only_paths(SCRIPTS_DIR, args.scripts_dir, args.bin_dir)
        dotfiles_dir = args.dotfiles_dir if args.dotfiles_dir is not None else Path.home() / "dotfiles"
        return scripts_dir, dotfiles_dir, bin_dir

    if args.scripts_dir:
        scripts_dir = args.scripts_dir
    elif env_scripts:
        scripts_dir = Path(env_scripts)
    else:
        scripts_dir = SCRIPTS_DIR

    if args.dotfiles_dir:
        dotfiles_dir = args.dotfiles_dir
    elif env_dotfiles:
        dotfiles_dir = Path(env_dotfiles)
    else:
        dotfiles_dir = Path.home() / "dotfiles"

    bin_dir = args.bin_dir if args.bin_dir else scripts_dir / "bin"
    return scripts_dir, dotfiles_dir, bin_dir


def _validate_repository_only_interpreter() -> None:
    """Ensure repository-only installation runs in the invoked checkout's own venv."""
    repository_root = SCRIPTS_DIR.resolve()
    expected_venv = repository_root / ".venv"
    actual_venv = VENV_DIR.resolve()
    venv_python = _venv_python()

    if actual_venv != expected_venv:
        raise RuntimeError(f"Repository-only setup requires .venv inside the invoked repository: {expected_venv}")
    if not venv_python.is_file():
        raise RuntimeError(f"Repository-only setup cannot find its venv interpreter: {venv_python}")
    try:
        active_prefix = Path(sys.prefix).resolve()
    except (OSError, RuntimeError) as exc:
        raise RuntimeError(f"Could not resolve the repository .venv interpreter: {exc}") from exc
    if active_prefix != expected_venv:
        raise RuntimeError(
            "Repository-only setup must run with the invoked repository's .venv interpreter "
            f"({venv_python}); active interpreter is {sys.executable} with prefix {sys.prefix}."
        )


def _configure_repository_only(repository_only: bool) -> None:
    """Set or clear the child-process marker for the current setup invocation."""
    if repository_only:
        _sanitize_repository_only_environment()
        os.environ[REPOSITORY_ONLY_ENV] = "1"
    else:
        os.environ.pop(REPOSITORY_ONLY_ENV, None)


def _build_sub_setups(setup_root: Path, repository_only: bool) -> list[tuple[Path, list[str]]]:
    """Return setup hooks, omitting integration wrappers in repository-only mode."""
    if repository_only:
        return [
            (setup_root / "modules" / "setup.py", []),
            (setup_root / "pscripts" / "modules" / "setup.py", []),
        ]
    return [
        (setup_root / "pyscripts" / "setup.py", []),
        (setup_root / "shell-scripts" / "setup.py", []),
        (setup_root / "modules" / "setup.py", []),
        (setup_root / "pscripts" / "setup.py", []),
    ]


def _run_wsl2_integration(repository_only: bool, verbose: bool) -> None:
    with setup_group("WSL2 Integration", 1):
        if repository_only:
            status_line("win32yank setup skipped (--repository-only)", "unchanged")
            return
        try:
            release = platform.uname().release
        except Exception:
            release = ""
        if "microsoft" in release.lower() and "WSL" in release.upper():
            run_setup(SCRIPTS_SETUP_PACKAGE_DIR / "setup_wsl2.py", "--verbose")
        else:
            status_line("win32yank setup skipped: not WSL2", "unchanged")


def _run_auto_activation(dotfiles_dir: Path, verbose: bool) -> None:
    try:
        from python_setup.venv_activation import setup_auto_activation
        ps_changed, bash_changed = setup_auto_activation(dotfiles_dir, verbose=verbose)
        if ps_changed or bash_changed:
            log_success("Auto-activation configured for Python venvs")
            if ps_changed:
                log_info(f"PowerShell: source {dotfiles_dir / 'dynamic' / 'venv_auto_activation.ps1'} in your profile")
            if bash_changed:
                log_info(f"Bash/Zsh: source {dotfiles_dir / 'dynamic' / 'venv_auto_activation.sh'} in your rc file")
        else:
            status_line("Auto-activation already configured", "unchanged")
    except Exception as e:
        log_warning(f"Could not setup venv auto-activation: {e}")
        log_info("You can manually run: setup-venv-activation -D /path/to/dotfiles")


def _run_environment_integrations(
    *,
    repository_only: bool,
    scripts_dir: Path,
    dotfiles_dir: Path,
    bin_dir: Path,
    skills_dirs: list[Path] | None,
    verbose: bool,
) -> None:
    """Run user-environment hooks only for the default, integrated setup mode."""
    if repository_only:
        with setup_group("User Environment Integration", 4):
            status_line("PATH/profile/skills/activation hooks skipped (--repository-only)", "unchanged")
        return

    with setup_group("Shell PATH Configuration", 1):
        path_args = ["--bin-dir", str(bin_dir), "--dotfiles-dir", str(dotfiles_dir), "--verbose"]
        run_setup(SCRIPTS_SETUP_PACKAGE_DIR / "setup_path.py", *path_args)

    with setup_group("PowerShell Profile Wiring", 1):
        run_setup(
            SCRIPTS_SETUP_PACKAGE_DIR / "setup_pwsh_profile.py",
            "--scripts-dir", str(scripts_dir), "--dotfiles-dir", str(dotfiles_dir), "--verbose",
        )

    with setup_group("Agent Skill Symlinks", 1):
        skill_args = ["--verbose"]
        for skills_dir in skills_dirs or []:
            skill_args.extend(["--skills-dir", str(skills_dir)])
        run_setup(SCRIPTS_SETUP_PACKAGE_DIR / "setup_skills.py", *skill_args)

    with setup_group("Virtual Environment Auto-Activation", 1):
        _run_auto_activation(dotfiles_dir, verbose)


# ─────────────────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────────────────
def main():
    global _is_verbose
    args = _BOOTSTRAP_ARGS if _BOOTSTRAP_ARGS is not None else parse_args()
    _configure_repository_only(args.repository_only)
    if args.repository_only:
        args.no_update_help = True
    _is_verbose = args.verbose

    try:
        scripts_dir, dotfiles_dir, bin_dir = _resolve_setup_directories(args)
        if args.repository_only:
            _validate_repository_only_interpreter()
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        raise SystemExit(2) from exc

    _log_init()
    _local_rb = SCRIPTS_DIR.parent / "shared-python-modules" / "packages" / "repo-bootstrap" / "src"
    if _local_rb.is_dir() and str(_local_rb) not in sys.path:
        sys.path.insert(0, str(_local_rb))
    try:
        from repo_bootstrap.console_ui import ConsoleUI, format_duration
        _ui = ConsoleUI(verbose=args.verbose)
        _ui.header("Scripts", "Bootstrap")
        _ui.kv("Mode", "repository-only" if args.repository_only else ("production" if args.production else "editable"))
        _ui.kv("Python", f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")
        _ui.kv("Environment", str(VENV_DIR) if args.verbose else ".venv")
        _ui.write("")
    except ImportError:
        _ui = None
        format_duration = None
    _setup_started = time.monotonic()

    with setup_group("Environment Checks", 1):
        leftover_count = report_or_repair_invalid_aebndl_dists(repair=args.repair_invalid_aebndl_dists)
        detail = "clean" if not leftover_count else f"{leftover_count} pip leftover(s) noted in setup_log.log"
        status_line("aebndl pip distribution health", "unchanged", detail)

    if args.no_venv:
        os.environ["SKIP_VENV_BOOTSTRAP"] = "1"

    if args.skip_reinstall is None:
        skip_reinstall = not args.force_reinstall
    else:
        skip_reinstall = args.skip_reinstall
    # soft_fail_modules is True by default, fail_fast inverts it
    soft_fail_modules = not args.fail_fast

    try:
        init_timer()
    except Exception:
        pass

    # Ensure reusable libraries come from their qualified distributions before local consumers install.
    from scripts_setup.shared_packages import ensure_shared_distributions

    if not ensure_shared_distributions(verbose=args.verbose):
        log_error("Shared Python package installation or validation failed; see the pip diagnostic above.")
        sys.exit(1)

    # Core modules — cross_platform is installed above as a shared distribution.
    with setup_group("Core Modules", 3):
        for name, path in [
            ("standard_ui", STANDARD_UI_SETUP_DIR),
            ("python_setup", PYTHON_SETUP_DIR),
            ("scripts_setup", SCRIPTS_SETUP_PACKAGE_DIR),
        ]:
            if path.is_dir() and ((path / "setup.py").exists() or (path / "pyproject.toml").exists()):
                ensure_module_installed(
                    name, path,
                    skip_reinstall=skip_reinstall,
                    editable=not args.production,
                    verbose=args.verbose,
                    soft_fail=soft_fail_modules,
                )
            else:
                log_warning(f"{name} setup files not found in {path} or it's not a directory.")

    _run_wsl2_integration(args.repository_only, args.verbose)

    # Sub-setups
    common_setup_args = [
        "--scripts-dir", str(scripts_dir),
        "--dotfiles-dir", str(dotfiles_dir),
        "--bin-dir", str(bin_dir),
    ]
    # Child output is always verbose in setup_log.log; compact terminal mode hides the stream.
    common_setup_args.append("--verbose")
    if skip_reinstall:
        common_setup_args.append("--skip-reinstall")
    else:
        common_setup_args.append("--no-skip-reinstall")
    if args.production:
        common_setup_args.append("--production")

    # Repository-only mode still installs packages, but managed wrapper discovery
    # replaces these alias-writing and symlink-oriented setup wrappers.
    sub_setups = _build_sub_setups(SCRIPTS_DIR, repository_only=args.repository_only)
    for full_script_path, extra_args in sub_setups:
        try:
            title_rel_path = full_script_path.relative_to(SCRIPTS_DIR)
        except ValueError:
            title_rel_path = full_script_path.name
        is_modules = full_script_path == MODULES_DIR / "setup.py"
        total = sum(1 for p in MODULES_DIR.iterdir() if p.is_dir()) if is_modules and MODULES_DIR.exists() else 1
        title = "Python Modules" if is_modules else f"Sub-setup: {title_rel_path}"
        with setup_group(title, total, modules=is_modules):
            run_setup(full_script_path, *(common_setup_args + extra_args), soft_fail_modules=soft_fail_modules)

    # Public module setup runs before pscripts so shared dependencies are ready.
    # Refresh wrappers after pscripts installs its console entry points.
    with setup_group("Console Launcher Refresh", 1):
        launcher_script = SCRIPTS_SETUP_PACKAGE_DIR / "launcher_generator.py"
        launcher_args = [
            "--apply",
            "--repo-root",
            str(scripts_dir),
            "--bin-dir",
            str(bin_dir),
            "--verbose",
        ]
        if args.repository_only:
            launcher_args.append("--cleanup")
        run_setup(launcher_script, *launcher_args)

    _run_environment_integrations(
        repository_only=args.repository_only,
        scripts_dir=scripts_dir,
        dotfiles_dir=dotfiles_dir,
        bin_dir=bin_dir,
        skills_dirs=args.skills_dir,
        verbose=args.verbose,
    )

    if args.verbose:
        try:
            print_global_elapsed()
        except Exception:
            pass

    with setup_group("Help Registry Drift Check", 1):
        if args.repository_only:
            status_line("Help registry drift check skipped (--repository-only)", "unchanged")
        else:
            _run_post_install_drift_check(args.no_update_help)

    failure_messages = [message for message in warnings if "failed" in message.lower()]
    run_failed = bool(errors or failure_messages)
    if errors:
        if warnings:
            log_warning(f"Setup completed with {len(errors)} error(s) and {len(warnings)} warning(s). See {ERROR_LOG}.")
        else:
            log_error(f"Setup completed with {len(errors)} error(s). See {ERROR_LOG}.")
    elif warnings:
        suffix = f" See {ERROR_LOG}." if run_failed else ""
        log_warning(f"Setup completed with {len(warnings)} warning(s).{suffix}")
    else:
        log_success("All setup steps completed successfully.")
    if run_failed:
        try:
            shutil.copyfile(GLOBAL_LOG, ERROR_LOG)
        except OSError as exc:
            log_error(f"Failed to copy verbose setup log to '{ERROR_LOG}': {exc}")
    if _ui is not None:
        _ui.write("")
        _ui.rule("muted")
        if errors:
            _ui.write(_ui.style(f"{_ui.glyphs.fail} Bootstrap finished with {len(errors)} error(s)", "bold_red"))
        else:
            _ui.write(_ui.style(f"{_ui.glyphs.ok} Bootstrap completed successfully", "bold_green"))
        if format_duration is not None:
            _ui.write(_ui.style(f"Elapsed: {format_duration(time.monotonic() - _setup_started)}", "muted"))
    sys.exit(1 if errors else 0)

if __name__ == "__main__":
    main()
