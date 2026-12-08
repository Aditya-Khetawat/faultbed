# ADR-0008: Tasks and futures hash by creation number; CLI targets keep their module name

- **Status:** Accepted (a decision taken under the delegation of 2026-12-05: it strengthens a guarantee and narrows no scope)
- **Date:** 2026-12-08

## Context

Two replay failures came up during the M5 hunts. Both artifacts were produced by a search and saved, then `faultbed replay` reported a trace-hash mismatch.

1. **Set order of tasks.** taskiq's `InMemoryBroker.wait_all()` awaits `list(self._running_tasks)`, a set of tasks: the background-task pattern the asyncio docs recommend. `asyncio.Task` hashes by `id()`, so the set iterates in memory-address order. The order in which the tasks are awaited decides when the caller resumes, and so the trace. Replaying one artifact eight times in one process matched twice, then stopped matching once earlier work had shifted the allocator. The existing limitation note covered this in principle ("set iteration order of objects"), but the pattern is too common in real libraries to leave to users.
2. **Module names in the trace.** procrastinate and taskiq derive task names from `__module__` (`pc_harness.work`, `tq_harness:job`), and those names reach the trace. The CLI imported `file.py:main` targets as `_faultbed_target_<stem>`, while pytest's default import mode and a plain import use `<stem>`. So an artifact recorded under one could not be replayed by the other.

## Decision

- Inside a simulation, `loop.create_task` builds a **`SimTask`** and `loop.create_future` a **`SimFuture`**. These are subclasses of `asyncio.Task` and `asyncio.Future` whose `__hash__` is a per-loop creation number, set before `Task.__init__` because an eager task runs its first step inside it. Equality stays identity. The patched `asyncio.eager_task_factory` builds `SimTask`s through `asyncio.create_eager_task_factory`. Sets of tasks and futures then iterate in an order fixed by the seed.
- The CLI imports a `file.py` target **under its own stem**, as pytest does, and falls back to the prefixed name only when a different module already holds that name (a file called `json.py`, for example).

## Consequences

- The background-task pattern, `asyncio.wait`'s sets and `asyncio.all_tasks()` are deterministic. Tested by `tests/runtime/test_set_order.py`, which churns the allocator between runs.
- Still nondeterministic, and documented in `limitations.md`: user objects without a custom `__hash__`, `asyncio.Future()` constructed directly, and custom task factories that build plain `asyncio.Task`s.
- A task is a Python-level subclass, so asyncio's C fast paths for exact `Task`s are not taken. This was not measured separately; M6's throughput benchmark will show the cost.
- Artifacts saved before this change can stop matching, if their program iterated a set of tasks or futures. No published artifact predates it.
