"""Differential fuzzing: random asyncio programs must produce identical timestamped logs on
SimEventLoop and on asyncio's own loop with a virtual clock (``ReferenceLoop``).

Programs use small delays that often tie, plus every primitive the conformance suite
covers. Every wait has a timeout, so programs always terminate.
"""

from __future__ import annotations

import asyncio
import random
from typing import Any

import pytest
from _reference_loop import Log, ReferenceLoop, describe, run_logged

from faultbed.runtime.loop import SimEventLoop

DELAYS = (0.0, 0.0, 0.001, 0.002, 0.002, 0.003, 0.005)
Op = tuple[Any, ...]


def gen_ops(rng: random.Random, depth: int, budget: list[int]) -> list[Op]:
    ops: list[Op] = []
    for _ in range(rng.randint(1, 5)):
        if budget[0] <= 0:
            break
        budget[0] -= 1
        nested = depth < 3
        kind = rng.choice(
            [
                "sleep",
                "sleep",
                "sleep",
                "event_set",
                "event_wait",
                "put",
                "get",
                "cancel",
                "await",
                "raise",
            ]
            + (
                ["spawn", "spawn", "lock", "gather", "timeout", "shield", "taskgroup"]
                if nested
                else []
            )
        )
        d = rng.choice(DELAYS)
        if kind == "sleep":
            ops.append(("sleep", d))
        elif kind in ("event_set", "event_wait"):
            ops.append((kind, rng.randrange(2), d))
        elif kind in ("put", "get"):
            ops.append((kind, rng.randrange(2), rng.randrange(100), d))
        elif kind in ("cancel", "await"):
            ops.append((kind, rng.randrange(4), d))
        elif kind == "raise":
            if rng.random() < 0.3:
                ops.append(("raise",))
        elif kind in ("spawn", "shield"):
            ops.append((kind, gen_ops(rng, depth + 1, budget)))
        elif kind in ("lock", "timeout"):
            ops.append((kind, rng.randrange(2), d, gen_ops(rng, depth + 1, budget)))
        else:  # gather, taskgroup
            ops.append((kind, [gen_ops(rng, depth + 1, budget) for _ in range(rng.randint(1, 3))]))
    return ops


def make_program(seed: int) -> Any:
    rng = random.Random(seed)
    program = gen_ops(rng, 0, [30])

    async def scenario(rec: Log) -> object:
        events = [asyncio.Event(), asyncio.Event()]
        locks = [asyncio.Lock(), asyncio.Lock()]
        queues: list[asyncio.Queue[int]] = [asyncio.Queue(maxsize=1), asyncio.Queue(maxsize=2)]
        children: list[asyncio.Task[None]] = []
        counter = [0]

        async def run(ops: list[Op], path: str) -> None:
            for i, op in enumerate(ops):
                here = f"{path}.{i}"
                kind = op[0]
                rec(here, kind)
                if kind == "sleep":
                    await asyncio.sleep(op[1])
                elif kind == "event_set":
                    events[op[1]].set()
                    await asyncio.sleep(op[2])
                    events[op[1]].clear()
                elif kind == "event_wait":
                    try:
                        await asyncio.wait_for(events[op[1]].wait(), timeout=op[2] + 0.001)
                        rec(here, "event seen")
                    except TimeoutError:
                        rec(here, "event timeout")
                elif kind == "put":
                    try:
                        await asyncio.wait_for(queues[op[1]].put(op[2]), timeout=op[3] + 0.001)
                    except TimeoutError:
                        rec(here, "put timeout")
                elif kind == "get":
                    try:
                        rec(
                            here,
                            "got",
                            await asyncio.wait_for(queues[op[1]].get(), timeout=op[3] + 0.001),
                        )
                    except TimeoutError:
                        rec(here, "get timeout")
                elif kind == "cancel":
                    if children:
                        child = children[op[1] % len(children)]
                        rec(here, "cancel ->", child.get_name(), child.cancel())
                    await asyncio.sleep(op[2])
                elif kind == "await":
                    if children:
                        child = children[op[1] % len(children)]
                        done, _ = await asyncio.wait({child}, timeout=op[2] + 0.001)
                        rec(here, "awaited", child.get_name(), bool(done))
                elif kind == "raise":
                    raise ValueError(here)
                elif kind == "spawn":
                    counter[0] += 1
                    name = f"child{counter[0]}"
                    children.append(asyncio.create_task(guarded(op[1], name), name=name))
                elif kind == "shield":
                    await asyncio.shield(guarded(op[1], f"{here}/shielded"))
                elif kind == "lock":
                    lock = locks[op[1]]
                    try:
                        async with asyncio.timeout(op[2] + 0.002):
                            await lock.acquire()
                    except TimeoutError:
                        rec(here, "lock timeout")
                        continue
                    try:
                        await run(op[3], here)
                    finally:
                        lock.release()
                elif kind == "timeout":
                    try:
                        async with asyncio.timeout(op[2] + 0.001):
                            await run(op[3], here)
                    except TimeoutError:
                        rec(here, "timed out")
                elif kind == "gather":
                    results = await asyncio.gather(
                        *(run(sub, f"{here}/{j}") for j, sub in enumerate(op[1])),
                        return_exceptions=True,
                    )
                    rec(
                        here,
                        "gathered",
                        [describe(r) if isinstance(r, BaseException) else r for r in results],
                    )
                elif kind == "taskgroup":
                    try:
                        async with asyncio.TaskGroup() as tg:
                            for j, sub in enumerate(op[1]):
                                tg.create_task(run(sub, f"{here}/{j}"))
                    except BaseExceptionGroup as eg:
                        rec(here, "taskgroup", describe(eg))

        async def guarded(ops: list[Op], name: str) -> None:
            try:
                await run(ops, name)
                rec(name, "finished")
            except asyncio.CancelledError:
                rec(name, "cancelled")
                raise
            except Exception as exc:
                rec(name, "failed", describe(exc))

        await guarded(program, "main")
        await asyncio.sleep(0.01)
        return [
            c.get_name() + ("/cancelled" if c.cancelled() else "") for c in children if c.done()
        ]

    return scenario


def compare(seed: int) -> list[str]:
    scenario = make_program(seed)
    sim = run_logged(SimEventLoop, scenario)
    ref = run_logged(ReferenceLoop, scenario)
    if sim != ref:
        first = next(
            i for i, (a, b) in enumerate(zip([*sim, ""], [*ref, ""], strict=False)) if a != b
        )
        pytest.fail(
            f"seed {seed}: logs diverge at line {first}\n"
            f"  sim: {sim[max(0, first - 3) : first + 2]}\n"
            f"  ref: {ref[max(0, first - 3) : first + 2]}"
        )
    return sim


@pytest.mark.parametrize("block", range(10))
def test_random_programs_match_real_asyncio(block: int) -> None:
    lines = 0
    for seed in range(block * 50, block * 50 + 50):
        lines += len(compare(seed))
    assert lines > 50 * 5


@pytest.mark.slow
def test_random_programs_match_real_asyncio_10k() -> None:
    for seed in range(10_000):
        compare(1_000_000 + seed)
