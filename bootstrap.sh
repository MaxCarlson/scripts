#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}" )" && pwd)"

VENV_DIR="$ROOT_DIR/.venv"
VENV_PYTHON="$VENV_DIR/bin/python"
SETUP_ARGS=()
SKIP_REINSTALL_SEEN=0
NO_SKIP_REINSTALL_SEEN=0

while [ "$#" -gt 0 ]; do
    case "$1" in
        -s|--skip-reinstall)
            SKIP_REINSTALL_SEEN=1
            SETUP_ARGS+=("--skip-reinstall")
            shift
            ;;
        --no-skip-reinstall)
            NO_SKIP_REINSTALL_SEEN=1
            SETUP_ARGS+=("--no-skip-reinstall")
            shift
            ;;
        -U|--no-update-help)
            SETUP_ARGS+=("--no-update-help")
            shift
            ;;
        --)
            shift
            while [ "$#" -gt 0 ]; do
                SETUP_ARGS+=("$1")
                shift
            done
            ;;
        *)
            SETUP_ARGS+=("$1")
            shift
            ;;
    esac
done

_ensure_pscripts_submodule() {
    if ! command -v git >/dev/null 2>&1; then
        if [ ! -f "$ROOT_DIR/pscripts/setup.py" ]; then
            echo "[ERROR] pscripts submodule is missing, and git is not available to initialize it." >&2
            exit 1
        fi
        return
    fi

    local expected=""
    expected="$(git -C "$ROOT_DIR" ls-tree HEAD pscripts 2>/dev/null | awk '{print $3}')"
    if [ -z "$expected" ]; then
        return
    fi

    local actual=""
    if [ -d "$ROOT_DIR/pscripts/.git" ] || [ -f "$ROOT_DIR/pscripts/.git" ]; then
        actual="$(git -C "$ROOT_DIR/pscripts" rev-parse HEAD 2>/dev/null || true)"
    fi

    if [ -f "$ROOT_DIR/pscripts/setup.py" ] && [ "$actual" = "$expected" ]; then
        return
    fi

    echo "[BOOTSTRAP] Ensuring pscripts submodule..."
    git -C "$ROOT_DIR" submodule sync -- pscripts >/dev/null 2>&1 || true
    if ! git -C "$ROOT_DIR" submodule update --init --recursive -- pscripts; then
        echo "[ERROR] Failed to initialize/update pscripts submodule." >&2
        echo "[ERROR] Check GitHub auth/network access, then rerun bootstrap." >&2
        exit 1
    fi

    if [ ! -f "$ROOT_DIR/pscripts/setup.py" ]; then
        echo "[ERROR] pscripts submodule initialized, but pscripts/setup.py is still missing." >&2
        exit 1
    fi
}

if [ "$SKIP_REINSTALL_SEEN" -eq 1 ] && [ "$NO_SKIP_REINSTALL_SEEN" -eq 1 ]; then
    echo "[ERROR] Use either --skip-reinstall or --no-skip-reinstall, not both." >&2
    exit 2
fi

_ensure_pscripts_submodule

echo "[BOOTSTRAP] Ensuring Python virtual environment..."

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

SYS_PYTHON="$(_find_system_python || true)"
if [ -z "$SYS_PYTHON" ]; then
    echo "[ERROR] No system python3 found on PATH (outside $VENV_DIR)." >&2
    exit 1
fi

_create_venv() {
    # Try uv first (faster), fallback to python -m venv.
    # Pin the interpreter explicitly: .python-version may name a uv-managed Python
    # that cannot be downloaded on Termux.
    if command -v uv >/dev/null 2>&1; then
        echo "[BOOTSTRAP] Using uv to create venv with $SYS_PYTHON..."
        # Set UV_LINK_MODE=copy for Termux/Android compatibility (suppress hardlink warnings)
        UV_LINK_MODE=copy uv venv --seed --python "$SYS_PYTHON" "$VENV_DIR" || return 1
    else
        echo "[BOOTSTRAP] Using $SYS_PYTHON -m venv..."
        "$SYS_PYTHON" -m venv "$VENV_DIR" || return 1
    fi
}

# 1) Create .venv if it doesn't exist, or recreate if Python version changed
if [ ! -x "$VENV_PYTHON" ]; then
    echo "[BOOTSTRAP] Creating .venv using system Python..."
    if ! _create_venv; then
        echo "[ERROR] Failed to create virtual environment" >&2
        exit 1
    fi
else
    # Detect Python version mismatch (e.g. Termux upgraded python 3.12 → 3.13)
    VENV_LIB_VER=$(ls "$VENV_DIR/lib/" 2>/dev/null | grep "^python" | head -1 | sed 's/^python//')
    SYS_PYTHON_VER=$("$SYS_PYTHON" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>/dev/null || echo "")
    if [ -n "$VENV_LIB_VER" ] && [ -n "$SYS_PYTHON_VER" ] && [ "$VENV_LIB_VER" != "$SYS_PYTHON_VER" ]; then
        echo "[BOOTSTRAP] Python version changed ($VENV_LIB_VER → $SYS_PYTHON_VER). Recreating venv..."
        rm -rf "$VENV_DIR"
        if ! _create_venv; then
            echo "[ERROR] Failed to recreate virtual environment" >&2
            exit 1
        fi
    fi
fi

# 1b) On Termux, expose pkg-installed Python packages (e.g. python-psutil) to the venv.
# PyPI sdists such as psutil refuse to build when sys.platform == "android" (Python 3.13+).
if [ -n "${TERMUX_VERSION:-}" ] || [[ "${PREFIX:-}" == *com.termux* ]]; then
    VENV_CFG="$VENV_DIR/pyvenv.cfg"
    if [ -f "$VENV_CFG" ] && ! command grep -q '^include-system-site-packages = true' "$VENV_CFG"; then
        echo "[BOOTSTRAP] Termux: enabling system site-packages for pkg-provided Python packages..."
        sed -i 's/^include-system-site-packages = .*/include-system-site-packages = true/' "$VENV_CFG"
    fi
    _missing_pkgs=()
    for _pkg in python-psutil python-numpy python-pillow python-lxml python-cryptography matplotlib; do
        if ! dpkg -s "$_pkg" >/dev/null 2>&1; then
            _missing_pkgs+=("$_pkg")
        fi
    done
    if [ "${#_missing_pkgs[@]}" -gt 0 ]; then
        echo "[BOOTSTRAP] Termux: prebuilt Python packages missing (PyPI builds fail or are very slow on Android)." >&2
        echo "[BOOTSTRAP] Termux: install them with: pkg install ${_missing_pkgs[*]}" >&2
    fi
fi

# 2) Ensure pip is available in venv
echo "[BOOTSTRAP] Ensuring pip is available in venv..."
env -u PYTHONPATH PYTHONNOUSERSITE=1 "$VENV_PYTHON" -m ensurepip --upgrade 2>/dev/null || true
env -u PYTHONPATH PYTHONNOUSERSITE=1 "$VENV_PYTHON" -m pip install --quiet --upgrade pip setuptools wheel

# 2b) On Termux, pkg-provided packages (e.g. matplotlib, python-cryptography) do not ship their
# pure-Python dependencies; install whatever `pip check` reports as missing.
if [ -n "${TERMUX_VERSION:-}" ] || [[ "${PREFIX:-}" == *com.termux* ]]; then
    _pip_missing=$(env -u PYTHONPATH PYTHONNOUSERSITE=1 "$VENV_PYTHON" -m pip check 2>/dev/null \
        | sed -n 's/.* requires \([A-Za-z0-9._-]*\), which is not installed\./\1/p' | sort -u | tr '\n' ' ' || true)
    if [ -n "${_pip_missing// /}" ]; then
        echo "[BOOTSTRAP] Termux: installing missing dependencies of system packages: $_pip_missing"
        # shellcheck disable=SC2086
        env -u PYTHONPATH PYTHONNOUSERSITE=1 "$VENV_PYTHON" -m pip install --quiet $_pip_missing || \
            echo "[BOOTSTRAP] Termux: some dependencies failed to install; continuing." >&2
    fi
fi

# 3) Install tomli if needed (for setup.py TOML parsing on Python < 3.11)
PYTHON_VERSION=$("$VENV_PYTHON" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
if "$VENV_PYTHON" -c "import sys; sys.exit(0 if sys.version_info < (3, 11) else 1)"; then
    echo "[BOOTSTRAP] Installing tomli for Python $PYTHON_VERSION..."
    env -u PYTHONPATH PYTHONNOUSERSITE=1 "$VENV_PYTHON" -m pip install --quiet tomli
fi

# 4) Execute repo setup (installs core modules, wires bin wrappers)
echo "[BOOTSTRAP] Running setup.py with venv Python..."
export PYTHONNOUSERSITE=1
export PYTHONPATH="$ROOT_DIR:$ROOT_DIR/modules"
exec "$VENV_PYTHON" "$ROOT_DIR/setup.py" "${SETUP_ARGS[@]}"
