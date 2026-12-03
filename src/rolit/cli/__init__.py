"""The `rolit-kit` command line (installs as `rolit-kit`, never as `rolit`)."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TextIO

from rolit import __version__
from rolit.cli.commands import COMMANDS
from rolit.cli.context import AppContext, ClientFactory, CommandRunner, _run_subprocess
from rolit.cli.errors import EXIT_FAILED, EXIT_USAGE, CliError
from rolit.cli.output import Output
from rolit.client.errors import RolitError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rolit-kit", description="Rolit Agent Kit")
    parser.add_argument("--version", "-V", action="store_true")
    parser.add_argument("--json", action="store_true", help="machine output: only JSON on stdout")
    sub = parser.add_subparsers(dest="command")
    for cmd in COMMANDS:
        sp = sub.add_parser(cmd.name, help=cmd.help)
        cmd.configure(sp)
        sp.add_argument(
            "--json", action="store_true", default=argparse.SUPPRESS, help=argparse.SUPPRESS
        )
    return parser


def main(
    argv: list[str] | None = None,
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    client_factory: ClientFactory | None = None,
    run_command: CommandRunner | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    args_in = sys.argv[1:] if argv is None else argv
    parser = build_parser()
    try:
        args = parser.parse_args(args_in)
    except SystemExit as exc:  # argparse exits on --help and on usage errors
        return int(exc.code) if isinstance(exc.code, int) else EXIT_USAGE
    out = Output(bool(args.json), stdout or sys.stdout, stderr or sys.stderr)
    if args.version:
        out.result({"version": __version__}, f"rolit-kit {__version__}")
        return 0
    if not args.command:
        parser.print_help(out.stderr)
        return EXIT_USAGE
    import os

    ctx = AppContext(
        out,
        cwd or Path.cwd(),
        env if env is not None else os.environ,
        client_factory,
        run_command or _run_subprocess,
    )
    command = next(c for c in COMMANDS if c.name == args.command)
    try:
        return command.run(args, ctx)
    except CliError as exc:
        out.error(f"rolit-kit {args.command}: {exc}")
        return exc.exit_code
    except RolitError as exc:
        out.error(f"rolit-kit {args.command}: {exc}")
        return EXIT_FAILED


__all__ = ["build_parser", "main"]
