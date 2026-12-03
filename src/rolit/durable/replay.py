"""Recovery after the backend's replay windows have elapsed.

Judgment replay lasts seven days. After that a repeated `run_id` silently executes and bills
as new work, and the response cannot tell us. So the SDK remembers when each `run_id` was
first used and, once the window has passed, issues a *new* `run_id` on purpose and reports it
as visible new spend instead of letting it happen unannounced.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from rolit.durable.store import RunStore
from rolit.memory.types import Scope

NAMESPACE = "judgment_replay"
SEVEN_DAYS = 7 * 24 * 3600.0
MAX_GENERATIONS = 1000


@dataclass(frozen=True, slots=True)
class ResolvedRunId:
    run_id: str
    new_spend: bool  # True only on the call that first issues a post-window run_id
    generation: int = 0


@dataclass(frozen=True, slots=True)
class NewSpend:
    original_run_id: str
    new_run_id: str
    age_seconds: float


@dataclass(slots=True)
class ReplayWindowGuard:
    store: RunStore
    scope: Scope
    window_seconds: float = SEVEN_DAYS
    margin_seconds: float = 3600.0  # treat the window as ending early; boundaries are fuzzy
    clock: Callable[[], float] = time.time
    on_new_spend: Callable[[NewSpend], None] | None = None

    def resolve(self, base_run_id: str) -> ResolvedRunId:
        now = self.clock()
        usable = self.window_seconds - self.margin_seconds
        for generation in range(MAX_GENERATIONS):
            key = base_run_id if generation == 0 else f"{base_run_id}:w{generation}"
            first = self.store.claimed_at(self.scope, NAMESPACE, key)
            if first is None:
                if not self.store.claim_key(self.scope, NAMESPACE, key):
                    continue  # lost a race: re-read on the next pass
                fresh = generation > 0
                if fresh and self.on_new_spend is not None:
                    base_first = self.store.claimed_at(self.scope, NAMESPACE, base_run_id) or now
                    self.on_new_spend(NewSpend(base_run_id, key, now - base_first))
                return ResolvedRunId(key, fresh, generation)
            if now - first < usable:
                return ResolvedRunId(key, False, generation)  # inside the window: replay is safe
        raise RuntimeError("replay window generations exhausted")
