"""The `rolit-kit` command line. Commands are specified in openspec/changes/agent-kit-1-0/specs/sdk-cli."""

import sys

from rolit import __version__


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args in (["--version"], ["-V"]):
        print(f"rolit-kit {__version__}")
        return 0
    print("rolit-kit: commands are not implemented yet. Run `rolit-kit --version`.", file=sys.stderr)
    return 2
