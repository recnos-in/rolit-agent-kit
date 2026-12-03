"""Template discovery and deterministic rendering."""

from __future__ import annotations

from pathlib import Path

from rolit.cli.errors import UsageError


def templates_root() -> Path:
    packaged = Path(__file__).resolve().parent.parent / "_templates"  # wheel layout
    if packaged.is_dir():
        return packaged
    return Path(__file__).resolve().parents[3] / "templates"  # source checkout


def available() -> list[str]:
    root = templates_root()
    # A template is a project: it has a `rolit.toml`. Other directories (e.g. connector
    # examples) are reference material, not something `init` can scaffold.
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if (p / "rolit.toml").is_file())


def render(template: str, name: str) -> dict[str, bytes]:
    """Relative path -> content. Deterministic: same inputs, same bytes."""
    root = templates_root() / template
    if not root.is_dir():
        raise UsageError(
            f"unknown template {template!r}. Available: {', '.join(available()) or 'none'}"
        )
    files: dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            rel = path.relative_to(root).as_posix()
            files[rel] = path.read_bytes().replace(b"{{name}}", name.encode())
    return files


def conflicts(target: Path, files: dict[str, bytes]) -> list[str]:
    return sorted(rel for rel in files if (target / rel).exists())


def write_all(target: Path, files: dict[str, bytes]) -> None:
    """Callers check `conflicts` first. `x` mode is a second guard against overwriting."""
    for rel, content in files.items():
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as fh:
            fh.write(content)
