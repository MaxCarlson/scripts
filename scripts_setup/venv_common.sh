# shellcheck shell=bash
# Shared virtual-environment helpers sourced by bootstrap.sh and bootstrap_latest.sh so both
# entry points create, recreate and prepare the repo .venv identically.
# Callers must set VENV_DIR (and VENV_PYTHON where noted) before using these functions.

# Termux (Android) needs the interpreter pinned explicitly; every other platform keeps the
# previous selection (plain `uv venv` / `python3 -m venv`).
IS_TERMUX=0
if [ -n "${TERMUX_VERSION:-}" ] || [[ "${PREFIX:-}" == *com.termux* ]]; then
    IS_TERMUX=1
fi

# Resolve the system python3, skipping this repo's own .venv/bin (often first on PATH).
_find_system_python() {
    local dir
    local IFS=':'
    for dir in $PATH; do
        [ -n "$dir" ] || continue
        case "$dir" in
            "$VENV_DIR"/*|"$VENV_DIR") continue ;;
        esac
        if [ -x "$dir/python3" ]; then
            echo "$dir/python3"
            return 0
        fi
    done
    return 1
}

# Sets SYS_PYTHON. Off Termux this stays the plain `python3` used before; on Termux it is the
# resolved system interpreter, because .python-version may name a uv-managed Python that
# cannot be downloaded there.
_select_venv_python() {
    SYS_PYTHON="python3"
    if [ "$IS_TERMUX" = "1" ]; then
        SYS_PYTHON="$(_find_system_python || true)"
        if [ -z "$SYS_PYTHON" ]; then
            echo "[ERROR] No system python3 found on PATH (outside $VENV_DIR)." >&2
            return 1
        fi
    fi
}

_create_venv() {
    # Try uv first (faster), fallback to python -m venv.
    if command -v uv >/dev/null 2>&1; then
        # Set UV_LINK_MODE=copy for Termux/Android compatibility (suppress hardlink warnings)
        if [ "$IS_TERMUX" = "1" ]; then
            echo "[BOOTSTRAP] Using uv to create venv with $SYS_PYTHON..."
            UV_LINK_MODE=copy uv venv --seed --python "$SYS_PYTHON" "$VENV_DIR" || return 1
        else
            echo "[BOOTSTRAP] Using uv to create venv..."
            UV_LINK_MODE=copy uv venv --seed "$VENV_DIR" || return 1
        fi
    else
        echo "[BOOTSTRAP] Using $SYS_PYTHON -m venv..."
        "$SYS_PYTHON" -m venv "$VENV_DIR" || return 1
    fi
}

# Replace the venv without ever losing the existing one: move it aside, create the new
# environment, and restore the original if creation fails.
_recreate_venv() {
    local backup="$VENV_DIR.replaced.$$"
    mv "$VENV_DIR" "$backup" || return 1
    if _create_venv; then
        rm -rf "$backup"
        return 0
    fi
    rm -rf "$VENV_DIR"
    mv "$backup" "$VENV_DIR"
    return 1
}

# Termux: expose pkg-installed Python packages (e.g. python-psutil) to the venv. PyPI sdists
# such as psutil refuse to build when sys.platform == "android" (Python 3.13+).
_termux_enable_system_site_packages() {
    local cfg="$VENV_DIR/pyvenv.cfg"
    if [ -f "$cfg" ] && ! command grep -q '^include-system-site-packages = true' "$cfg"; then
        echo "[BOOTSTRAP] Termux: enabling system site-packages for pkg-provided Python packages..."
        sed -i 's/^include-system-site-packages = .*/include-system-site-packages = true/' "$cfg"
    fi
}

# Termux pkg-provided Python distributions whose pure-Python dependencies may be missing.
_TERMUX_PKG_DISTS="psutil numpy pillow lxml cryptography matplotlib"

# stdin: `pip check` output. stdout: unique missing dependency names, but only for
# dependencies of the allowlisted pkg-provided distributions above. Nothing else that
# `pip check` reports is ever installed automatically.
_filter_termux_missing_deps() {
    awk -v allow="$_TERMUX_PKG_DISTS" '
        BEGIN { n = split(allow, a, " "); for (i = 1; i <= n; i++) ok[a[i]] = 1 }
        / requires [A-Za-z0-9._-]+, which is not installed\.$/ {
            requirer = tolower($1)
            dep = $0
            sub(/^.* requires /, "", dep)
            sub(/, which is not installed\.$/, "", dep)
            if ((requirer in ok) && dep ~ /^[A-Za-z0-9][A-Za-z0-9._-]*$/) print dep
        }' | sort -u
}

# Termux: pkg-provided packages do not ship their pure-Python dependencies; install what
# `pip check` reports missing for them (allowlisted requirers only). Needs VENV_PYTHON.
_termux_repair_missing_deps() {
    local missing
    missing=$(env -u PYTHONPATH PYTHONNOUSERSITE=1 "$VENV_PYTHON" -m pip check 2>/dev/null \
        | _filter_termux_missing_deps | tr '\n' ' ' || true)
    if [ -n "${missing// /}" ]; then
        echo "[BOOTSTRAP] Termux: installing missing dependencies of system packages: $missing"
        # shellcheck disable=SC2086
        env -u PYTHONPATH PYTHONNOUSERSITE=1 "$VENV_PYTHON" -m pip install --quiet $missing || \
            echo "[BOOTSTRAP] Termux: some dependencies failed to install; continuing." >&2
    fi
}
