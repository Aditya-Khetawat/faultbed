"""asyncio conformance (brief §6): each scenario runs on SimEventLoop and on asyncio's own
loop with a virtual clock (``ReferenceLoop``); the timestamped event logs must be identical.
Each test also asserts the asyncio semantics it is about, so a bug shared by both loops
cannot pass silently.
"""

from __future__ import annotations

import asyncio
import contextvars
import gc

import pytest
from _reference_loop import Log, ReferenceLoop, Scenario, describe, run_logged

from faultbed.runtime.loop import SimEventLoop


def same(scenario: Scenario) -> list[str]:
    sim = run_logged(SimEventLoop, scenario)
    ref = run_logged(ReferenceLoop, scenario)
    assert sim == ref
    return sim


def has(log: list[str], line: str) -> bool:
    return line in log


# --- sleep / gather / wait ----------------------------------------------------------------


def test_sleep() -> None:
    async def s(rec: Log) -> object:
        rec("a", await asyncio.sleep(0, result="zero"))
        rec("b", await asyncio.sleep(1.5, result="x"))
        await asyncio.sleep(-3)
        rec("c")
        return None

    log = same(s)
    assert log[:3] == ["0.000000 a zero", "1.500000 b x", "1.500000 c"]


def test_gather_order_exceptions_and_cancellation() -> None:
    async def s(rec: Log) -> object:
        async def job(name: str, d: float, fail: bool = False) -> str:
            try:
                await asyncio.sleep(d)
            except asyncio.CancelledError:
                rec("cancelled", name)
                raise
            if fail:
                raise ValueError(name)
            rec("done", name)
            return name

        rec("results", await asyncio.gather(job("a", 3), job("b", 1), job("c", 2)))
        rec(
            "with errors",
            await asyncio.gather(job("d", 1, True), job("e", 2), return_exceptions=True),
        )
        try:
            await asyncio.gather(job("f", 1, True), job("g", 5))
        except ValueError as e:
            rec("first error", e)
        await asyncio.sleep(10)  # g keeps running after gather raised
        outer = asyncio.gather(job("h", 5), job("i", 5))
        await asyncio.sleep(1)
        outer.cancel()
        try:
            await outer
        except asyncio.CancelledError:
            rec("gather cancelled")
        return None

    log = same(s)
    assert has(log, "3.000000 results ['a', 'b', 'c']")
    assert has(log, "5.000000 with errors [ValueError('d'), 'e']")
    assert has(log, "6.000000 first error f")
    assert has(log, "10.000000 done g")
    assert "gather cancelled" in log[-2]


def test_wait_modes_and_timeout() -> None:
    async def s(rec: Log) -> object:
        async def job(d: float, fail: bool = False) -> float:
            await asyncio.sleep(d)
            if fail:
                raise KeyError(d)
            return d

        tasks = [asyncio.create_task(job(d)) for d in (3, 1, 2)]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        rec("first", sorted(t.result() for t in done), len(pending))
        tasks2 = [asyncio.create_task(job(1, fail=True)), asyncio.create_task(job(4))]
        done, pending = await asyncio.wait(tasks2, return_when=asyncio.FIRST_EXCEPTION)
        rec("first exc", len(done), len(pending))
        done, pending = await asyncio.wait(tasks + tasks2, timeout=0.5)
        rec("timeout", len(done), len(pending))
        done, pending = await asyncio.wait(tasks + tasks2)
        rec("all", len(done), len(pending))
        return None

    log = same(s)
    assert has(log, "1.000000 first [1] 2")
    assert has(log, "2.000000 first exc 1 1")
    assert has(log, "2.500000 timeout 3 2")
    assert has(log, "5.000000 all 5 0")


# --- wait_for / timeout -------------------------------------------------------------------


def test_wait_for_and_timeout_cancellation_semantics() -> None:
    async def s(rec: Log) -> object:
        async def slow(name: str) -> str:
            try:
                await asyncio.sleep(100)
            except asyncio.CancelledError:
                rec("inner cancelled", name)
                raise
            return name

        try:
            await asyncio.wait_for(slow("w"), timeout=5)
        except TimeoutError:
            rec("wait_for timed out")
        rec("wait_for ok", await asyncio.wait_for(asyncio.sleep(1, "r"), timeout=5))
        try:
            async with asyncio.timeout(2) as cm:
                await slow("t")
        except TimeoutError:
            rec("timeout expired", cm.expired())
        async with asyncio.timeout(None) as cm:
            cm.reschedule(asyncio.get_running_loop().time() + 3)
            try:
                await slow("r")
            except asyncio.CancelledError:
                rec("rescheduled inner saw cancel")
                raise
        return None

    log = same(s)
    assert has(log, "5.000000 inner cancelled w")
    assert has(log, "5.000000 wait_for timed out")
    assert has(log, "6.000000 wait_for ok r")
    assert has(log, "8.000000 timeout expired True")
    assert "11.000000 scenario raised TimeoutError()" in log


def test_outer_cancellation_of_wait_for_cancels_inner() -> None:
    async def s(rec: Log) -> object:
        async def inner() -> None:
            try:
                await asyncio.sleep(50)
            except asyncio.CancelledError:
                rec("inner cancelled")
                raise

        t = asyncio.create_task(asyncio.wait_for(inner(), timeout=10))
        await asyncio.sleep(1)
        t.cancel("stop")
        try:
            await t
        except asyncio.CancelledError as e:
            rec("outer cancelled", e.args)
        return None

    log = same(s)
    assert has(log, "1.000000 inner cancelled")


# --- TaskGroup ----------------------------------------------------------------------------


def test_taskgroup_success_failure_and_exception_groups() -> None:
    async def s(rec: Log) -> object:
        async def ok(d: float) -> float:
            await asyncio.sleep(d)
            return d

        async def bad(d: float, exc: BaseException) -> None:
            await asyncio.sleep(d)
            raise exc

        async def victim() -> None:
            try:
                await asyncio.sleep(100)
            except asyncio.CancelledError:
                rec("sibling cancelled")
                raise

        async with asyncio.TaskGroup() as tg:
            a = tg.create_task(ok(2))
            b = tg.create_task(ok(1))
        rec("all ok", a.result(), b.result())
        try:
            async with asyncio.TaskGroup() as tg:
                tg.create_task(victim())
                tg.create_task(bad(1, ValueError("v")))
                tg.create_task(bad(1, KeyError("k")))
        except* ValueError as eg:
            rec("caught", describe(eg))
        except* KeyError as eg:
            rec("caught", describe(eg))
        try:
            async with asyncio.TaskGroup() as tg:
                tg.create_task(victim())
                await asyncio.sleep(1)
                raise RuntimeError("body")
        except BaseExceptionGroup as eg:
            rec("body error", describe(eg))
        return None

    log = same(s)
    assert has(log, "2.000000 all ok 2 1")
    assert has(log, "3.000000 caught ExceptionGroup[ValueError(v)]")
    assert has(log, "3.000000 caught ExceptionGroup[KeyError(k)]")
    assert has(log, "4.000000 body error ExceptionGroup[RuntimeError(body)]")
    assert log.count("3.000000 sibling cancelled") == 1


# --- synchronisation primitives -----------------------------------------------------------


def test_queue_family() -> None:
    async def s(rec: Log) -> object:
        q: asyncio.Queue[int] = asyncio.Queue(maxsize=2)

        async def producer() -> None:
            for i in range(5):
                await q.put(i)
                rec("put", i)

        async def consumer() -> None:
            while True:
                i = await q.get()
                await asyncio.sleep(1)
                rec("got", i)
                q.task_done()

        c = asyncio.create_task(consumer())
        await producer()
        await q.join()
        rec("joined")
        c.cancel()
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            rec("empty")
        pq: asyncio.PriorityQueue[int] = asyncio.PriorityQueue()
        lq: asyncio.LifoQueue[int] = asyncio.LifoQueue()
        for v in (3, 1, 2):
            pq.put_nowait(v)
            lq.put_nowait(v)
        rec(
            "prio", [pq.get_nowait() for _ in range(3)], "lifo", [lq.get_nowait() for _ in range(3)]
        )
        return None

    log = same(s)
    assert has(log, "5.000000 joined")
    assert has(log, "5.000000 prio [1, 2, 3] lifo [2, 1, 3]")


def test_event_lock_semaphore_condition() -> None:
    async def s(rec: Log) -> object:
        ev = asyncio.Event()
        lock = asyncio.Lock()
        sem = asyncio.Semaphore(2)
        cond = asyncio.Condition()
        items: list[int] = []

        async def waiter(i: int) -> None:
            await ev.wait()
            rec("woke", i)
            async with lock:
                rec("locked", i)
                await asyncio.sleep(1)
            async with sem:
                rec("sem", i)
                await asyncio.sleep(2)

        async def setter() -> None:
            await asyncio.sleep(1)
            ev.set()

        async def cons(i: int) -> None:
            async with cond:
                await cond.wait_for(lambda: bool(items))
                rec("cond got", i, items.pop())

        async def prod() -> None:
            for v in (10, 20, 30):
                await asyncio.sleep(1)
                async with cond:
                    items.append(v)
                    cond.notify(1)

        await asyncio.gather(
            *(waiter(i) for i in range(3)), setter(), *(cons(i) for i in range(3)), prod()
        )
        try:
            await asyncio.wait_for(ev.wait(), 0.1)
            rec("event still set")
        except TimeoutError:
            rec("bug")
        bs = asyncio.BoundedSemaphore(1)
        try:
            bs.release()
        except ValueError:
            rec("bounded over-release")
        return None

    log = same(s)
    assert [line.split()[2] for line in log if " locked " in line] == ["0", "1", "2"]
    assert has(log, "1.000000 cond got 0 10")


def test_lock_waiter_cancelled_while_waiting_does_not_leak_the_lock() -> None:
    async def s(rec: Log) -> object:
        lock = asyncio.Lock()

        async def holder() -> None:
            async with lock:
                await asyncio.sleep(5)

        async def waiter() -> None:
            async with lock:
                rec("waiter got lock")

        h = asyncio.create_task(holder())
        await asyncio.sleep(0)
        w = asyncio.create_task(waiter())
        await asyncio.sleep(1)
        w.cancel()
        await asyncio.gather(w, return_exceptions=True)
        await h
        rec("locked after", lock.locked())
        return None

    log = same(s)
    assert has(log, "5.000000 locked after False")
    assert not any("waiter got lock" in line for line in log)


# --- shield and cancellation --------------------------------------------------------------


def test_shield() -> None:
    async def s(rec: Log) -> object:
        async def work() -> str:
            await asyncio.sleep(3)
            rec("inner finished")
            return "w"

        inner = asyncio.ensure_future(work())
        outer = asyncio.shield(inner)
        await asyncio.sleep(1)
        outer.cancel()
        try:
            await outer
        except asyncio.CancelledError:
            rec("outer cancelled")
        rec("inner result", await inner)
        return None

    log = same(s)
    assert has(log, "1.000000 outer cancelled")
    assert has(log, "3.000000 inner result w")


def test_cancellation_propagation_uncancel_and_messages() -> None:
    async def s(rec: Log) -> object:
        async def leaf() -> None:
            await asyncio.sleep(10)

        async def middle() -> None:
            try:
                await leaf()
            finally:
                rec("middle finally")

        t = asyncio.create_task(middle())
        await asyncio.sleep(1)
        rec("cancel returns", t.cancel("why"), "cancelling", t.cancelling())
        try:
            await t
        except asyncio.CancelledError as e:
            rec("propagated", e.args, t.cancelled())
        rec("cancel done task", t.cancel())

        async def stubborn() -> str:
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                rec("swallowed", asyncio.current_task().uncancel())  # type: ignore[union-attr]
            await asyncio.sleep(1)
            return "survived"

        st = asyncio.create_task(stubborn())
        await asyncio.sleep(1)
        st.cancel()
        rec("stubborn", await st)
        return None

    log = same(s)
    assert has(log, "1.000000 cancel returns True cancelling 1")
    assert has(log, "1.000000 middle finally")
    assert has(log, "1.000000 propagated ('why',) True")
    assert has(log, "1.000000 cancel done task False")
    assert has(log, "3.000000 stubborn survived")


# --- async generators, contextvars, exception handler -------------------------------------


def test_async_generators_and_shutdown() -> None:
    async def s(rec: Log) -> object:
        async def ticker(name: str):  # type: ignore[no-untyped-def]
            try:
                for i in range(100):
                    await asyncio.sleep(1)
                    yield i
            finally:
                rec("agen finally", name)

        async for i in ticker("broken"):
            if i == 2:
                break
        explicit = ticker("closed")
        rec("first", await anext(explicit))
        await explicit.aclose()
        global _LEFT_OPEN
        _LEFT_OPEN = ticker("left open")  # closed by loop.shutdown_asyncgens() in asyncio.run
        rec("left open first", await anext(_LEFT_OPEN))
        return None

    log = same(s)
    assert has(log, "4.000000 agen finally closed")
    assert log[-1].endswith("agen finally left open")


_LEFT_OPEN: object = None


def test_contextvars_propagation() -> None:
    var: contextvars.ContextVar[str] = contextvars.ContextVar("var", default="unset")

    async def s(rec: Log) -> object:
        var.set("parent")

        async def child() -> None:
            rec("child sees", var.get())
            var.set("child")
            await asyncio.sleep(1)
            rec("child still", var.get())

        await asyncio.create_task(child())
        rec("parent sees", var.get())
        ctx = contextvars.copy_context()
        ctx.run(var.set, "ctx")
        asyncio.get_running_loop().call_soon(lambda: rec("callback sees", var.get()), context=ctx)
        await asyncio.sleep(0)
        return None

    log = same(s)
    assert has(log, "0.000000 child sees parent")
    assert has(log, "1.000000 parent sees parent")
    assert has(log, "1.000000 callback sees ctx")


def test_unhandled_task_exception_reaches_the_exception_handler() -> None:
    async def s(rec: Log) -> object:
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(
            lambda _l, ctx: rec("handler", ctx["message"], describe(ctx["exception"]))
        )

        async def boom() -> None:
            await asyncio.sleep(1)
            raise ValueError("lost")

        asyncio.create_task(boom())  # noqa: RUF006 - dropped on purpose: nobody retrieves it
        await asyncio.sleep(2)
        gc.collect()
        loop.call_soon(lambda: 1 / 0)
        await asyncio.sleep(0)
        return None

    log = same(s)
    assert has(log, "1.000000 handler Task exception was never retrieved ValueError(lost)")
    assert any("ZeroDivisionError" in line for line in log)


@pytest.mark.parametrize("n", [1, 7, 50])
def test_many_equal_deadline_timers_keep_insertion_order(n: int) -> None:
    async def s(rec: Log) -> object:
        await asyncio.gather(*(asyncio.sleep(1, i) for i in range(n)))
        loop = asyncio.get_running_loop()
        for i in range(n):
            loop.call_later(1, rec, "timer", i)
        await asyncio.sleep(2)
        return None

    log = same(s)
    assert [line.split()[-1] for line in log if " timer " in line] == [str(i) for i in range(n)]
