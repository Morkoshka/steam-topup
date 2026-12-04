import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from steam_topup.scheduler import NotReady, Scheduler, Task, TryLater

START = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


class Stop(Exception):
    pass


class Clock:
    """Fake time for one task loop: sleep() moves it forward at once; a sleep past `stop_at` ends the test."""

    def __init__(self, hours: float) -> None:
        self.at = START
        self.stop_at = START + timedelta(hours=hours)

    def now(self) -> datetime:
        return self.at

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(0)  # let the other loops run
        if self.at + timedelta(seconds=seconds) > self.stop_at:
            raise Stop
        self.at += timedelta(seconds=seconds)


def job(clock: Clock, runs: list, name: str, fail_first: int = 0, error: type[Exception] = RuntimeError):
    async def run():
        runs.append((name, clock.now()))
        if sum(1 for n, _ in runs if n == name) <= fail_first:
            raise error("boom")
        return "ok"

    return run


def run_forever(tasks, clock: Clock, **kwargs) -> None:
    with pytest.raises(ExceptionGroup) as raised:
        asyncio.run(Scheduler(tasks, now=clock.now, sleep=clock.sleep, **kwargs).run_forever())
    assert raised.group_contains(Stop)


def test_task_runs_on_its_interval():
    clock, runs = Clock(3.5), []
    run_forever([Task("hourly", timedelta(hours=1), job(clock, runs, "hourly"))], clock)
    assert [at - START for _, at in runs] == [timedelta(hours=h) for h in range(4)]


def test_every_task_starts_at_once():
    clock, runs = Clock(0), []
    tasks = [
        Task("a", timedelta(hours=1), job(clock, runs, "a")),
        Task("b", timedelta(days=1), job(clock, runs, "b")),
    ]
    run_forever(tasks, clock)
    assert sorted(runs) == [("a", START), ("b", START)]


def test_first_run_waits_for_fresh_data():
    clock, runs = Clock(1), []
    last = START - timedelta(minutes=20)
    run_forever([Task("market", timedelta(hours=1), job(clock, runs, "market"), last_done=lambda: last)], clock)
    assert [at for _, at in runs] == [START + timedelta(minutes=40)]


def test_old_data_runs_at_once():
    clock, runs = Clock(0), []
    last = START - timedelta(days=3)
    run_forever([Task("market", timedelta(hours=1), job(clock, runs, "market"), last_done=lambda: last)], clock)
    assert [at for _, at in runs] == [START]


def test_failures_retry_sooner_and_back_off(caplog):
    clock, runs = Clock(10), []
    task = Task("rates", timedelta(hours=4), job(clock, runs, "rates", fail_first=4))
    run_forever([task], clock, retry=timedelta(minutes=15))
    gaps = [b - a for (_, a), (_, b) in zip(runs, runs[1:], strict=False)]
    # 4 failures: 15, 30, 60, 120 min; then a success and the normal 4 h
    assert gaps == [timedelta(minutes=m) for m in (15, 30, 60, 120, 240)]
    assert "rates: failed" in caplog.text


def test_retry_is_never_later_than_the_interval():
    clock, runs = Clock(3), []
    task = Task("books", timedelta(hours=1), job(clock, runs, "books", fail_first=10))
    run_forever([task], clock, retry=timedelta(minutes=45))
    gaps = [b - a for (_, a), (_, b) in zip(runs, runs[1:], strict=False)]
    assert gaps == [timedelta(minutes=45), timedelta(hours=1), timedelta(hours=1)]


def test_not_ready_is_a_warning_without_traceback(caplog):
    clock, runs = Clock(0), []
    task = Task("books", timedelta(hours=1), job(clock, runs, "books", fail_first=1, error=NotReady))
    assert asyncio.run(Scheduler([task]).run_once()) is False
    assert "books: not ready: boom" in caplog.text
    assert "Traceback" not in caplog.text


def test_try_later_is_one_warning_line(caplog):
    clock, runs = Clock(0), []
    task = Task("rates", timedelta(hours=1), job(clock, runs, "rates", fail_first=1, error=TryLater))
    assert asyncio.run(Scheduler([task]).run_once()) is False
    assert "rates: boom" in caplog.text
    assert "Traceback" not in caplog.text


def test_run_once_runs_all_in_order_and_reports_failure():
    clock, runs = Clock(0), []
    tasks = [
        Task("a", timedelta(hours=1), job(clock, runs, "a")),
        Task("b", timedelta(hours=1), job(clock, runs, "b", fail_first=1)),
        Task("c", timedelta(hours=1), job(clock, runs, "c")),
    ]
    assert asyncio.run(Scheduler(tasks).run_once()) is False
    assert [name for name, _ in runs] == ["a", "b", "c"]


def test_names_must_be_unique():
    async def nothing():
        return None

    with pytest.raises(ValueError):
        Scheduler([Task("x", timedelta(hours=1), nothing), Task("x", timedelta(hours=2), nothing)])
