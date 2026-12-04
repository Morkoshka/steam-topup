"""One HTTP client for every Steam request of the process: a rate limit per endpoint, priorities, a cache and retries.

- Each endpoint ("orderbook", "price_history", "priceoverview", "inventory") has its own gate: at most one request per
  `[steam.min_interval]` seconds. priceoverview is limited much harder than the order book, so they never share one.
- Waiting requests go through the gate by priority: tracking bought items first, then the user's requests, then the
  search for deals. Within one priority they keep their order.
- HTTP 429 closes the endpoint's gate for a growing pause (doubling up to `[steam].max_backoff`), then the request is
  repeated. A success resets the pause.
- Answers are cached in memory for `[steam.cache_ttl]` seconds per endpoint.
"""

import asyncio
import contextlib
import heapq
import itertools
from enum import IntEnum
from typing import Any

import httpx

from steam_topup.config import Steam

HEADERS = {"User-Agent": "Mozilla/5.0", "Accept-Language": "en-US,en;q=0.9"}


class Priority(IntEnum):
    TRACKING = 0  # items already bought
    USER = 1  # the owner is waiting for an answer
    DEALS = 2  # background search


class SteamError(Exception):
    pass


class RateLimited(SteamError):
    """Steam kept answering 429 after every retry."""


class _Gate:
    """Lets one request through per `interval` seconds, the waiting ones by (priority, arrival)."""

    def __init__(self, interval: float) -> None:
        self.interval = interval
        self.next_at = 0.0  # loop time when the next request may go
        self.backoff = 0.0  # current pause after 429, 0 when the last answer was fine
        self._heap: list[tuple[int, int]] = []
        self._seq = itertools.count()
        self._cond = asyncio.Condition()

    async def acquire(self, priority: int) -> None:
        loop = asyncio.get_running_loop()
        entry = (priority, next(self._seq))
        async with self._cond:
            heapq.heappush(self._heap, entry)
            self._cond.notify_all()  # a waiter with a lower priority may be sleeping until its turn
            try:
                while True:
                    if self._heap[0] != entry:
                        await self._cond.wait()
                        continue
                    delay = self.next_at - loop.time()
                    if delay <= 0:
                        heapq.heappop(self._heap)
                        self.next_at = loop.time() + self.interval
                        self._cond.notify_all()
                        return
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._cond.wait(), delay)
            except BaseException:
                if entry in self._heap:
                    self._heap.remove(entry)
                    heapq.heapify(self._heap)
                    self._cond.notify_all()
                raise

    def penalize(self, first: float, longest: float) -> float:
        """Close the gate after a 429 for a pause twice as long as the last one."""
        self.backoff = min(longest, self.backoff * 2 if self.backoff else first)
        self.next_at = max(self.next_at, asyncio.get_running_loop().time() + self.backoff)
        return self.backoff


class SteamClient:
    """Use as `async with SteamClient(config.steam) as client:`, one per process."""

    def __init__(
        self,
        config: Steam,
        *,
        proxy: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        first_backoff: float = 30.0,
        retries: int = 4,
        timeout: float = 30.0,
    ) -> None:
        self.config = config
        self.first_backoff = first_backoff
        self.retries = retries
        self._http = httpx.AsyncClient(
            base_url=config.base_url,
            headers=HEADERS,
            timeout=timeout,
            proxy=proxy,
            transport=transport,
            follow_redirects=True,
        )
        self._gates: dict[str, _Gate] = {}
        self._cache: dict[tuple, tuple[float, Any]] = {}

    async def __aenter__(self) -> "SteamClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    def _gate(self, endpoint: str) -> _Gate:
        if endpoint not in self._gates:
            self._gates[endpoint] = _Gate(self.config.min_interval.get(endpoint, 1.0))
        return self._gates[endpoint]

    async def get_json(
        self,
        endpoint: str,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        priority: Priority = Priority.USER,
        use_cache: bool = True,
    ) -> Any:
        """GET `path` through the gate of `endpoint` and return the parsed JSON."""
        params = params or {}
        key = (path, tuple(sorted((k, str(v)) for k, v in params.items())))
        loop = asyncio.get_running_loop()
        ttl = self.config.cache_ttl.get(endpoint, 0)
        cached = self._cache.get(key)
        if use_cache and cached and cached[0] > loop.time():
            return cached[1]

        gate = self._gate(endpoint)
        for attempt in range(self.retries + 1):
            await gate.acquire(priority)
            try:
                response = await self._http.get(path, params=params)
            except httpx.TransportError as e:
                if attempt == self.retries:
                    raise SteamError(f"{endpoint}: {e!r}") from e
                continue  # the next pass waits for the gate again
            if response.status_code == 429:
                if attempt == self.retries:
                    raise RateLimited(f"{endpoint}: HTTP 429 after {self.retries + 1} attempts")
                gate.penalize(self.first_backoff, self.config.max_backoff)
                continue
            if response.status_code >= 500 and attempt < self.retries:
                continue
            if response.status_code != 200:
                raise SteamError(f"{endpoint}: HTTP {response.status_code}")
            gate.backoff = 0.0
            try:
                data = response.json()
            except ValueError:
                # Old addresses answer HTML: Steam has probably changed the market again
                raise SteamError(f"{endpoint}: the answer is not JSON") from None
            if ttl > 0:
                self._cache[key] = (loop.time() + ttl, data)
            return data
        raise AssertionError("unreachable")
