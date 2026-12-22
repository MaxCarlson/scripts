"""Command-line interface for supported Windows settings."""

import argparse
from dataclasses import asdict
import getpass
import json
import sys
import warnings
from typing import Optional

from . import __version__
from .autologin import Backend, ConfigurationError, check_enable, disable, enable
from .windows import WindowsBackend


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="windows-manager", description=__doc__)
    root.add_argument("-V", "--version", action="version", version=__version__)
    commands = root.add_subparsers(dest="command", required=True)
    status = commands.add_parser("status", help="Report every supported setting")
    status.add_argument("-j", "--json", action="store_true")
    autologin = commands.add_parser("autologin", help="Inspect or configure automatic console logon")
    actions = autologin.add_subparsers(dest="action", required=True)
    substatus = actions.add_parser("status", help="Read automatic logon configuration")
    substatus.add_argument("-j", "--json", action="store_true")
    on = actions.add_parser("enable", help="Configure automatic logon for a local account (preview by default)")
    on.add_argument("-u", "--username", required=True, help="Bare local Windows account name")
    off = actions.add_parser("disable", help="Switch off automatic logon and remove saved credentials")
    for command in (on, off):
        mode = command.add_mutually_exclusive_group()
        mode.add_argument("-a", "--apply", action="store_true", help="Apply changes (requires elevation)")
        mode.add_argument("-n", "--dry-run", action="store_true", help="Preview without changes (default)")
        command.add_argument("-j", "--json", action="store_true")
    return root


def _password() -> str:
    if not sys.stdin.isatty():
        raise ConfigurationError("An interactive local terminal is required; password input cannot be redirected")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            return getpass.getpass("Current Windows account password (not PIN): ")
    except (getpass.GetPassWarning, EOFError) as error:
        raise ConfigurationError("Cannot securely prompt for the password in this terminal") from error


def _report(data: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, indent=2))
        return
    for section, value in data.items():
        if isinstance(value, dict):
            print(f"{section}:")
            for name, item in value.items():
                print(f"  {name}: {item}")
        else:
            print(f"{section}: {value}")


def main(argv: Optional[list[str]] = None, *, backend: Optional[Backend] = None) -> int:
    args = parser().parse_args(argv)
    try:
        native = backend if backend is not None else WindowsBackend()
        if args.command == "status" or args.action == "status":
            state = native.status()
            _report({"autologin": asdict(state), "enable_blockers": state.blockers()}, args.json)
            return 0
        if args.action == "enable":
            check_enable(native, args.username)
            account = f"{native.computer_name()}\\{args.username}"
            if not args.apply:
                _report({"dry_run": True, "operation": "enable", "account": account,
                         "note": "No password requested or settings changed"}, args.json)
                return 0
            native.require_admin()
            print("Warning: automatic console logon allows physical access to this account.", file=sys.stderr)
            state = enable(native, args.username, _password())
        else:
            if not args.apply:
                _report({"dry_run": True, "operation": "disable",
                         "note": "Would disable logon and delete stored credentials"}, args.json)
                return 0
            state = disable(native)
        _report({"operation": args.action, "autologin": asdict(state),
                 "note": "Configuration checked; actual logon behavior requires a controlled reboot test"}, args.json)
        return 0
    except (ConfigurationError, OSError) as error:
        print(f"windows-manager: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("windows-manager: cancelled", file=sys.stderr)
        return 130
