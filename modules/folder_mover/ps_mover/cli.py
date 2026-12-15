"""Command line entry point of psmover (the `psmover` console script and `python -m ps_mover`)."""

from __future__ import annotations

from .mover import build_parser, main

__all__ = ["main", "build_parser"]
