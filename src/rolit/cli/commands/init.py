"""`rolit-kit init <template>`: scaffold a project; never overwrite."""

from __future__ import annotations

import argparse
from pathlib import Path

from rolit.cli import templates
from rolit.cli.context import AppContext
from rolit.cli.errors import EXIT_FAILED, EXIT_OK


class InitCommand:
    name, help = "init", "Scaffold a project from a template"

    def configure(self, p: argparse.ArgumentParser) -> None:
        p.add_argument("template", nargs="?", help="template name (omit to list)")
        p.add_argument("--dir", help="target directory (default: ./<template>)")
        p.add_argument("--name", help="project name (default: directory name)")

    def run(self, args: argparse.Namespace, ctx: AppContext) -> int:
        if not args.template:
            names = templates.available()
            ctx.out.result({"templates": names}, "Templates: " + (", ".join(names) or "none"))
            return EXIT_OK
        target = Path(args.dir) if args.dir else Path(args.template)
        target = target if target.is_absolute() else ctx.cwd / target
        files = templates.render(args.template, args.name or target.name)
        clash = templates.conflicts(target, files)
        if clash:  # stop and list; write nothing
            ctx.out.result({"error": "conflicts", "conflicts": clash})
            ctx.out.error("refusing to overwrite existing files:\n  " + "\n  ".join(clash))
            return EXIT_FAILED
        templates.write_all(target, files)
        ctx.out.result(
            {"created": sorted(files), "dir": str(target)},
            f"Created {len(files)} files in {target}\nNext: cd {target.name} && "
            "rolit-kit eval --fixture",
        )
        return EXIT_OK
