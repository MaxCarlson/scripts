"""Operational CLI for the loopback notification broker host."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional, Sequence

from notifications.broker_host import BrokerHostConfig
from notifications.broker_service import (
    get_broker_status,
    health_broker,
    install_broker_task,
    start_broker,
    stop_broker,
    uninstall_broker_task,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scripts-notify-broker",
        description="Preview-first controls for the authenticated loopback notification broker host.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("status", "health", "start", "stop", "install", "uninstall"):
        subparser = subparsers.add_parser(command)
        subparser.add_argument("-H", "--host", default=None, help="Loopback host (only 127.0.0.1 is accepted).")
        subparser.add_argument("-p", "--port", type=int, default=None, help="Broker port (default: 1236).")
        subparser.add_argument("-d", "--db", default=None, help="SQLite database path override.")
        subparser.add_argument("-t", "--token-file", default=None, help="Shared broker token path override.")
        subparser.add_argument(
            "-s", "--state-dir", default=None, help="Private broker state and log directory override."
        )
        subparser.add_argument("-j", "--json", action="store_true", help="Output machine-readable JSON.")
        if command in {"start", "stop", "install", "uninstall"}:
            subparser.add_argument(
                "-a", "--apply", action="store_true", help="Apply the operation; default is a preview."
            )
    return parser


def _config(args: argparse.Namespace) -> BrokerHostConfig:
    current = BrokerHostConfig.from_environment()
    return BrokerHostConfig(
        db_path=Path(args.db) if args.db else current.db_path,
        host=args.host or current.host,
        port=args.port if args.port is not None else current.port,
        token_file=Path(args.token_file) if args.token_file else current.effective_token_file,
        state_dir=Path(args.state_dir) if args.state_dir else current.effective_state_dir,
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = _config(args)
        if args.command == "status":
            result = get_broker_status(config)
        elif args.command == "health":
            result = health_broker(config)
        elif args.command == "start":
            result = start_broker(config, apply=args.apply)
        elif args.command == "stop":
            result = stop_broker(config, apply=args.apply)
        elif args.command == "install":
            result = install_broker_task(config, apply=args.apply)
        elif args.command == "uninstall":
            result = uninstall_broker_task(config, apply=args.apply)
        else:
            result = {"ok": False, "error": "unknown_command"}
    except Exception as exc:
        result = {"ok": False, "state": "error", "error": str(exc)[:512]}
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
