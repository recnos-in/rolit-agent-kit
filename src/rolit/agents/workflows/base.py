"""Pipeline pattern: ordered steps over a shared context; each step is independently testable."""

from __future__ import annotations

from typing import Generic, Protocol, TypeVar

C = TypeVar("C")
C_contra = TypeVar("C_contra", contravariant=True)


class Step(Protocol[C_contra]):
    name: str

    def run(self, ctx: C_contra) -> None: ...


class Pipeline(Generic[C]):
    def __init__(self, steps: list[Step[C]]) -> None:
        self.steps = steps

    def run(self, ctx: C) -> C:
        for step in self.steps:
            step.run(ctx)
        return ctx
