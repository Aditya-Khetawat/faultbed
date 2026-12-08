"""faultbed harness for ag2ai/faststream (tested: main at 8fc6ae1, after 0.7.9).

The real RedisBroker and list subscribers run against a small in-memory Redis (``FakeRedis``
below: the list commands the subscribers and publisher use). Every command gets a
simulated latency before and after it, so a message can be popped server-side while the
reply is still in flight, as on a network. Scenario choices: subscriber kind (single,
``max_workers`` concurrent, batch), handler durations and failures, publishing that
overlaps the graceful ``broker.stop()``, and when the stop starts.

Lists have no acknowledgement: a popped message exists only in the subscriber. So with
handlers that finish well inside ``graceful_timeout``:
  1. every published message is either handled (its handler started) or still in Redis
     after ``broker.stop()`` returns: none is lost;
  2. no message is handled twice;
  3. never more than ``max_workers`` handlers run at once;
  4. no handler is cancelled: graceful stop lets every started handler finish.

0.7.9 loses messages in 1. with ``max_workers > 1`` (faststream#3366, fixed on main by
#3377); this harness targets main.
"""

from __future__ import annotations

import asyncio
import collections
from dataclasses import dataclass, field
from typing import Any

from faststream.redis import ListSub, RedisBroker
from faststream.redis.configs import state

from faultbed import Check, LatencyDist, Sim, SimConfig

NET = LatencyDist.uniform(0.0, 0.02, steps=5)
WORK = LatencyDist.uniform(0.0, 0.5, steps=6)
GRACEFUL = 3.0  # well above the longest handler
CONFIG = SimConfig()
MESSAGES = 8


class FakeRedis:
    """The list commands used by faststream's list subscribers and publisher."""

    def __init__(self, sim: Sim) -> None:
        self.sim = sim
        self.lists: dict[str, collections.deque[bytes]] = collections.defaultdict(collections.deque)
        self.changed = asyncio.Event()
        self.pushed: list[bytes] = []

    async def _net(self) -> None:
        await asyncio.sleep(self.sim.choices.latency("redis.net", NET))

    async def ping(self) -> bool:
        return True

    async def rpush(self, key: str, *values: bytes) -> int:
        await self._net()
        self.lists[key].extend(values)
        self.pushed.extend(values)
        self.changed.set()
        size = len(self.lists[key])
        await self._net()
        return size

    async def lpop(self, name: str, count: int | None = None) -> Any:
        await self._net()
        q = self.lists[name]
        if count is None:
            out: Any = q.popleft() if q else None
        else:
            out = [q.popleft() for _ in range(min(count, len(q)))] or None
        await self._net()
        return out

    async def blpop(self, key: str, timeout: float = 0) -> Any:  # noqa: ASYNC109 - redis-py signature
        await self._net()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not self.lists[key]:
            self.changed.clear()
            remaining = deadline - loop.time()
            if remaining <= 0:
                await self._net()
                return None
            try:
                await asyncio.wait_for(self.changed.wait(), remaining)
            except TimeoutError:
                pass
        value = self.lists[key].popleft()
        await self._net()  # popped server-side; the reply is in flight
        return (key.encode(), value)

    async def aclose(self) -> None:
        pass


@dataclass
class Observed:
    started: collections.Counter[int] = field(default_factory=collections.Counter)
    running: int = 0
    max_running: int = 0
    cancelled: list[int] = field(default_factory=list)


async def main(sim: Sim) -> dict[str, Any]:
    obs = Observed()
    fake = FakeRedis(sim)

    async def fake_connect(self: Any) -> Any:
        self._client = fake
        self._connected = True
        return fake

    state.RedisConnectionState.connect = fake_connect  # type: ignore[method-assign]

    choose = sim.choices.choose
    kind = ["single", "concurrent", "batch"][choose("scenario.kind", 3)]
    max_workers = 1 + choose("scenario.max_workers", 4) if kind == "concurrent" else 1
    broker = RedisBroker(graceful_timeout=GRACEFUL)
    poll = [0.05, 0.3][choose("scenario.polling", 2)]

    async def run_handler(ids: list[int]) -> None:
        for i in ids:
            obs.started[i] += 1
        obs.running += 1
        obs.max_running = max(obs.max_running, obs.running)
        try:
            await asyncio.sleep(sim.choices.latency("handler.work", WORK))
            if sim.choices.chance("handler.fails", 0.2):
                raise RuntimeError("handler failed")
        except asyncio.CancelledError:
            obs.cancelled.extend(ids)
            raise
        finally:
            obs.running -= 1

    if kind == "batch":

        @broker.subscriber(list=ListSub("q", batch=True, max_records=3, polling_interval=poll))
        async def handle_batch(items: list[int]) -> None:
            await run_handler(items)

    else:

        @broker.subscriber(list=ListSub("q", polling_interval=poll), max_workers=max_workers)
        async def handle(i: int) -> None:
            await run_handler([i])

    sim.invariant(
        Check(
            "concurrency",
            lambda: _check(
                obs.max_running <= max_workers,
                f"{obs.max_running} handlers ran at once with max_workers={max_workers}",
            ),
        )
    )

    await broker.start()
    # A separate producer, as another service would be: it keeps publishing while the
    # consumer broker stops.
    producer = RedisBroker()
    await producer.connect()
    published: list[int] = []
    id_of: dict[bytes, int] = {}

    async def publisher() -> None:
        for i in range(MESSAGES):
            await asyncio.sleep(sim.choices.latency("publish.gap", NET))
            await producer.publish(i, list="q")
            id_of[fake.pushed[-1]] = i  # one publisher, so the last push is this one
            published.append(i)

    pub = asyncio.create_task(publisher())
    await asyncio.sleep(sim.choices.latency("stop.at", WORK))
    await broker.stop()
    await pub
    await producer.stop()
    remaining = [id_of[v] for v in fake.lists["q"]]

    twice = sorted(i for i, n in obs.started.items() if n > 1)
    _check(not twice, f"[{kind}, max_workers={max_workers}] handled twice: {twice}")
    _check(
        not obs.cancelled,
        f"[{kind}, max_workers={max_workers}] handlers cancelled by a graceful stop "
        f"(graceful_timeout={GRACEFUL}): {obs.cancelled}",
    )
    lost = sorted(set(published) - set(obs.started) - set(remaining))
    _check(
        not lost,
        f"[{kind}, max_workers={max_workers}, polling={poll}] messages removed from Redis "
        f"and never handled: {lost} (handled {sorted(obs.started)}, left {remaining})",
    )
    return {"kind": kind, "handled": len(obs.started), "left": len(remaining)}


def _check(ok: bool, message: str) -> None:
    assert ok, message
