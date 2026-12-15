#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$ROOT_DIR/.venv"
VENV_PYTHON="$VENV_DIR/bin/python"

if [ ! -x "$VENV_PYTHON" ]; then
    for arg in "$@"; do
        if [ "$arg" = "--dry-run" ]; then
            echo "[DRY RUN] Would create .venv; package inventory unavailable until it exists."
            exit 0
        fi
    done
    echo "[BOOTSTRAP LATEST] Creating missing .venv..."
    SYS_PYTHON=""
    IFS=':' read -r -a _path_dirs <<< "$PATH"
    for _dir in "${_path_dirs[@]}"; do
        case "$_dir" in "$VENV_DIR"|"$VENV_DIR"/*|"") continue ;; esac
        if [ -x "$_dir/python3" ]; then SYS_PYTHON="$_dir/python3"; break; fi
    done
    if [ -z "$SYS_PYTHON" ]; then
        echo "[ERROR] No system python3 found on PATH." >&2
        exit 1
    fi
    # Pin the interpreter: .python-version may name a uv-managed Python unavailable on Termux.
    if command -v uv >/dev/null 2>&1; then
        UV_LINK_MODE=copy uv venv --seed --python "$SYS_PYTHON" "$VENV_DIR"
    else
        "$SYS_PYTHON" -m venv "$VENV_DIR"
    fi
fi

if ! env -u PYTHONPATH PYTHONNOUSERSITE=1 "$VENV_PYTHON" -m pip --version >/dev/null 2>&1; then
    for arg in "$@"; do
        if [ "$arg" = "--dry-run" ]; then
            echo "[DRY RUN] pip is missing; would run ensurepip."
            exit 0
        fi
    done
    env -u PYTHONPATH PYTHONNOUSERSITE=1 "$VENV_PYTHON" -m ensurepip --upgrade
fi

exec env -u PYTHONPATH PYTHONNOUSERSITE=1 "$VENV_PYTHON" "$ROOT_DIR/bootstrap_latest.py" "$@"
