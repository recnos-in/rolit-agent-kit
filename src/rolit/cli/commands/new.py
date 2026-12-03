"""`rolit-kit new "<description>"`: draft a project with a model, show a diff, never overwrite."""

from __future__ import annotations

import argparse
import difflib
import json
import re
from pathlib import Path, PurePosixPath

from rolit.cli import templates
from rolit.cli.context import AppContext
from rolit.cli.errors import EXIT_FAILED, EXIT_OK, CliError

ALLOWED_TOP = {
    "agent.py",
    "rolit.toml",
    "README.md",
    ".env.example",
    ".gitignore",
    "evals",
    "fixtures",
    "tools",
}

SYSTEM = """You scaffold a Rolit agent project. Reply with ONLY a JSON object:
{"files": {"<relative path>": "<file content>"}}.
Required files: rolit.toml, agent.py (must define build() returning
rolit.cli.project.ProjectSpec), evals/cases.json (golden cases with deterministic graders),
fixtures/* (synthetic data only, no real personal data), .env.example (no real keys).
Tool stubs must not perform external writes."""


class DraftError(CliError):
    pass


def parse_files(reply: str) -> dict[str, str]:
    """Extract and validate the model's file map. Paths are confined to the project."""
    match = re.search(r"\{.*\}", reply, re.DOTALL)
    try:
        files = json.loads(match.group(0))["files"] if match else None
    except (json.JSONDecodeError, KeyError, TypeError):
        files = None
    if not isinstance(files, dict) or not files:
        raise DraftError('the model did not return a usable {"files": {...}} object')
    clean: dict[str, str] = {}
    for rel, content in files.items():
        p = PurePosixPath(str(rel))
        if p.is_absolute() or ".." in p.parts or not p.parts or p.parts[0] not in ALLOWED_TOP:
            raise DraftError(f"refusing path outside the project layout: {rel!r}")
        if not isinstance(content, str):
            raise DraftError(f"file {rel!r} is not text")
        clean[str(p)] = content
    for required in ("rolit.toml", "agent.py"):
        if required not in clean:
            raise DraftError(f"the draft is missing {required}")
    return clean


def render_diff(files: dict[str, str]) -> str:
    out: list[str] = []
    for rel, content in sorted(files.items()):
        out += difflib.unified_diff([], content.splitlines(), "/dev/null", f"b/{rel}", lineterm="")
    return "\n".join(out)


class NewCommand:
    name, help = "new", "Draft a project from a description (uses a model; billed)"

    def configure(self, p: argparse.ArgumentParser) -> None:
        p.add_argument("description")
        p.add_argument("--dir", help="target directory (default: ./<slug>)")
        p.add_argument("--model", help="model id; must be eligible for your key")
        p.add_argument("--write", action="store_true", help="apply the diff (default: show only)")

    def run(self, args: argparse.Namespace, ctx: AppContext) -> int:
        slug = re.sub(r"[^a-z0-9]+", "-", args.description.lower()).strip("-")[:40] or "agent"
        target = Path(args.dir) if args.dir else Path(slug)
        target = target if target.is_absolute() else ctx.cwd / target
        client = ctx.client()
        available = [m.id for m in client.models.list().data]  # discovered at runtime
        model = args.model or (available[0] if available else None)
        if model is None or model not in available:
            raise DraftError(
                f"model {model!r} is not available to this key. Available: {available}"
            )
        ctx.out.info(
            f"drafting with {model} (one billed chat call); nothing is written "
            "unless you pass --write"
        )
        reply = client.chat.create(
            model=model,
            messages=[
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": args.description},
            ],
        ).text
        files = parse_files(reply)
        encoded = {k: v.encode() for k, v in files.items()}
        clash = templates.conflicts(target, encoded)
        if clash:
            ctx.out.error("refusing to overwrite existing files:\n  " + "\n  ".join(clash))
            return EXIT_FAILED
        diff = render_diff(files)
        written = False
        if args.write:
            templates.write_all(target, encoded)
            written = True
        ctx.out.result(
            {"model": model, "files": sorted(files), "written": written, "diff": diff},
            diff
            + "\n\n"
            + (
                f"Wrote {len(files)} files to {target}.\n"
                "agent.py is model-written code and runs during `eval`: read it first.\n"
                "`run --live` stays refused until `rolit-kit eval --fixture` passes."
                if written
                else "Review the diff, then re-run with --write to apply it."
            ),
        )
        return EXIT_OK
