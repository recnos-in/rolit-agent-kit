"""Customer-run scheduler: bounded schedules, deduplicated fires, explicit concurrency policy.

It is tick-driven so the customer owns the process (a loop, cron job or worker). Safe to run
in several processes: a fire is claimed through the store, so each scheduled time starts once.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from enum import Enum

from rolit.durable.store import RunStore
from rolit.durable.types import Fire, FireState
from rolit.memory.types import Scope


class Concurrency(str, Enum):
    SKIP = "skip"  # a fire while the previous run is active is recorded and not started
    ALLOW = "allow"  # start regardless
    QUEUE = "queue"  # hold one fire and start it when the active run finishes


@dataclass(frozen=True, slots=True)
class Every:
    """Fixed interval from `start`, bounded by `until` and/or `max_fires`."""

    seconds: float
    start: float
    until: float | None = None
    max_fires: int | None = None

    def __post_init__(self) -> None:
        if self.seconds <= 0:
            raise ValueError("interval must be positive")
        if self.until is None and self.max_fires is None:
            raise ValueError("a schedule must be bounded: set `until` or `max_fires`")

    def due(self, now: float) -> Iterator[float]:
        """Every scheduled time <= now, oldest first (so a stalled scheduler catches up once)."""
        n = 0
        t = self.start
        while (
            t <= now
            and (self.max_fires is None or n < self.max_fires)
            and (self.until is None or t <= self.until)
        ):
            yield t
            n += 1
            t = self.start + n * self.seconds


@dataclass(frozen=True, slots=True)
class Trigger:
    name: str
    schedule: Every
    concurrency: Concurrency = Concurrency.SKIP
    max_catch_up: int = 1  # only the newest N missed fires start; older ones are recorded skipped


Launcher = Callable[[Trigger, Fire], str]  # starts a run, returns its run_id
IsActive = Callable[[str], bool]


@dataclass(slots=True)
class Scheduler:
    store: RunStore
    scope: Scope
    launch: Launcher
    is_active: IsActive

    def tick(self, trigger: Trigger, now: float) -> list[Fire]:
        """Evaluate one trigger. Returns the fires whose state changed on this tick."""
        changed: list[Fire] = []
        due = list(trigger.schedule.due(now))
        seen = {f.fire_key for f in self.store.fires(self.scope, trigger.name)}
        for i, at in enumerate(due):
            key = f"{trigger.name}:{at:.3f}"
            if key in seen:
                continue  # already handled by this or another process: never overwrite it
            if i < len(due) - trigger.max_catch_up:
                skipped = Fire(trigger.name, key, at, FireState.SKIPPED, error="missed_catch_up")
                if self.store.upsert_fire(self.scope, skipped):
                    changed.append(skipped)
                continue
            changed.append(self._fire(trigger, Fire(trigger.name, key, at, FireState.STARTED)))
        changed.extend(self._drain_queue(trigger))
        return changed

    def _fire(self, trigger: Trigger, fire: Fire) -> Fire:
        if trigger.concurrency is not Concurrency.ALLOW and self._active(trigger):
            state = (
                FireState.QUEUED if trigger.concurrency is Concurrency.QUEUE else FireState.SKIPPED
            )
            held = Fire(
                fire.trigger, fire.fire_key, fire.scheduled_at, state, error="previous_run_active"
            )
            self.store.upsert_fire(self.scope, held)
            return held
        return self._start(trigger, fire)

    def _start(self, trigger: Trigger, fire: Fire) -> Fire:
        # One atomic claim per fire: of several scheduler processes, exactly one launches it.
        if not self.store.claim_key(self.scope, f"fire:{trigger.name}", fire.fire_key):
            return fire
        try:
            run_id = self.launch(trigger, fire)
        except Exception as exc:  # noqa: BLE001 - observable failure state, never silent
            failed = Fire(
                fire.trigger,
                fire.fire_key,
                fire.scheduled_at,
                FireState.FAILED,
                error=f"{type(exc).__name__}: {exc}",
            )
            self.store.upsert_fire(self.scope, failed)
            return failed
        started = Fire(fire.trigger, fire.fire_key, fire.scheduled_at, FireState.STARTED, run_id)
        self.store.upsert_fire(self.scope, started)
        return started

    def _drain_queue(self, trigger: Trigger) -> list[Fire]:
        if trigger.concurrency is not Concurrency.QUEUE or self._active(trigger):
            return []
        queued = self.store.fires(self.scope, trigger.name, [FireState.QUEUED])
        if not queued:
            return []
        for extra in queued[:-1]:  # hold at most one: older queued fires are superseded
            self.store.upsert_fire(
                self.scope,
                Fire(
                    extra.trigger,
                    extra.fire_key,
                    extra.scheduled_at,
                    FireState.SKIPPED,
                    error="superseded",
                ),
            )
        return [self._start(trigger, queued[-1])]

    def _active(self, trigger: Trigger) -> bool:
        started = self.store.fires(self.scope, trigger.name, [FireState.STARTED])
        return any(f.run_id is not None and self.is_active(f.run_id) for f in started)

    def status(self, trigger: Trigger) -> dict[str, int]:
        """Observable counts by state, including skips and failures."""
        counts: dict[str, int] = {}
        for f in self.store.fires(self.scope, trigger.name):
            counts[f.state.value] = counts.get(f.state.value, 0) + 1
        return counts
