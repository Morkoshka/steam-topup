"""Periodic tasks of the process: each runs every `every`, in its own loop, so a slow or failing one holds no other.

- The first run waits for `last_done() + every`: tasks read when their data was last refreshed from the db, so a
  restart does not download a market again that was downloaded an hour ago.
- A failed run is repeated after `retry`, doubling with each failure in a row, but never later than `every`.
- `TryLater` is an expected failure (a rate limit), `NotReady` one of its kinds: the task lacks data another task
  brings (no offers yet). Both are logged as one warning line without a traceback and repeated like any failure.
- `run_once()` runs every task once, in the given order, for `collect --once` and manual checks.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

log = logging.getLogger(__name__)

RETRY = timedelta(minutes=15)


class TryLater(Exception):
    """The task cannot run now for an expected reason (a rate limit): logged as a warning, repeated after `retry`."""


class NotReady(TryLater):
    """The task cannot run yet: data from another task is missing."""


@dataclass(frozen=True)
class Task:
    name: str
    every: timedelta
    job: Callable[[], Awaitable[str | None]]  # returns a short report for the log
    last_done: Callable[[], datetime | None] = lambda: None  # when its data was last refreshed, None: run now


def _now() -> datetime:
    return datetime.now(UTC)


class Scheduler:
    def __init__(
        self,
        tasks: Sequence[Task],
        *,
        retry: timedelta = RETRY,
        now: Callable[[], datetime] = _now,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    ) -> None:
        names = [t.name for t in tasks]
        if len(set(names)) != len(names):
            raise ValueError(f"task names repeat: {names}")
        self.tasks = list(tasks)
        self.retry = retry
        self.now = now
        self.sleep = sleep

    async def run_once(self) -> bool:
        """Every task once, one after another. True when none failed."""
        results = [await self._run(task) for task in self.tasks]
        return all(results)

    async def run_forever(self) -> None:
        async with asyncio.TaskGroup() as group:
            for task in self.tasks:
                group.create_task(self._loop(task), name=task.name)

    async def _loop(self, task: Task) -> None:
        try:
            last = task.last_done()
        except Exception:
            log.exception("%s: cannot tell when it last ran, running now", task.name)
            last = None
        due = last + task.every if last else self.now()
        failures = 0
        while True:
            wait = (due - self.now()).total_seconds()
            if wait > 0:
                log.debug("%s: next run in %.0f s", task.name, wait)
                await self.sleep(wait)
            started = self.now()
            if await self._run(task):
                failures = 0
                due = started + task.every
            else:
                failures += 1
                due = self.now() + min(self.retry * 2 ** (failures - 1), task.every)
                log.info("%s: next try at %s", task.name, due.strftime("%Y-%m-%d %H:%M UTC"))

    async def _run(self, task: Task) -> bool:
        started = time.monotonic()
        try:
            report = await task.job()
        except NotReady as e:
            log.warning("%s: not ready: %s", task.name, e)
            return False
        except TryLater as e:
            log.warning("%s: %s", task.name, e)
            return False
        except Exception:
            log.exception("%s: failed", task.name)
            return False
        log.info("%s: %s (%.1f s)", task.name, report or "done", time.monotonic() - started)
        return True
