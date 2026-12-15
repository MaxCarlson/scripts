#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$ROOT_DIR/.venv"
VENV_PYTHON="$VENV_DIR/bin/python"

# Shared venv helpers (also used by bootstrap.sh) so both entry points build identical environments.
# shellcheck source=scripts_setup/venv_common.sh
source "$ROOT_DIR/scripts_setup/venv_common.sh"

DRY_RUN=0
for arg in "$@"; do
    if [ "$arg" = "--dry-run" ]; then DRY_RUN=1; fi
done

if [ ! -x "$VENV_PYTHON" ]; then
    if [ "$DRY_RUN" = "1" ]; then
        echo "[DRY RUN] Would create .venv; package inventory unavailable until it exists."
        exit 0
    fi
    echo "[BOOTSTRAP LATEST] Creating missing .venv..."
    _select_venv_python || exit 1
    if ! _create_venv; then
        echo "[ERROR] Failed to create virtual environment" >&2
        exit 1
    fi
    if [ "$IS_TERMUX" = "1" ]; then
        _termux_enable_system_site_packages
        _termux_repair_missing_deps
    fi
fi

if ! env -u PYTHONPATH PYTHONNOUSERSITE=1 "$VENV_PYTHON" -m pip --version >/dev/null 2>&1; then
    if [ "$DRY_RUN" = "1" ]; then
        echo "[DRY RUN] pip is missing; would run ensurepip."
        exit 0
    fi
    env -u PYTHONPATH PYTHONNOUSERSITE=1 "$VENV_PYTHON" -m ensurepip --upgrade
fi

exec env -u PYTHONPATH PYTHONNOUSERSITE=1 "$VENV_PYTHON" "$ROOT_DIR/bootstrap_latest.py" "$@"
