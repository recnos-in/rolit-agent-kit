"""Command pattern: each command registers its parser and runs. New commands plug in here."""

from __future__ import annotations

import argparse
from typing import Protocol

from rolit.cli.context import AppContext


class Command(Protocol):
    name: str
    help: str

    def configure(self, parser: argparse.ArgumentParser) -> None: ...
    def run(self, args: argparse.Namespace, ctx: AppContext) -> int: ...
