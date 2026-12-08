"""Typed errors for run stores and the action journal."""

from __future__ import annotations


class RunStoreError(Exception):
    pass


class RunNotFound(RunStoreError):
    """Also raised for another tenant's run."""


class RunExists(RunStoreError):
    pass


class RunTerminal(RunStoreError):
    """Terminal states are immutable: late updates are rejected."""


class RunActive(RunStoreError):
    """Only terminal runs can be deleted: cancel the run first."""


class RevisionConflict(RunStoreError):
    def __init__(self, expected: int, actual: int) -> None:
        super().__init__(f"expected revision {expected}, found {actual}")
        self.expected, self.actual = expected, actual


class LeaseLost(RunStoreError):
    """Expired, superseded by a newer fencing token, or held by someone else."""


class LeaseHeld(RunStoreError):
    pass


class IntentConflict(RunStoreError):
    """Same action key, different payload: the logical action changed under a fixed key."""


class SchemaNotMigrated(RunStoreError):
    pass
