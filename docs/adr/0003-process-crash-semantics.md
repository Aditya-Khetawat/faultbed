# ADR-0003: Process crashes are implemented by context ownership; "kill" drops callbacks

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

faultbed needs simulated processes ([design goals](../design-goals.md#processes)) that own the tasks they spawn and can crash in two ways. A "kill -9" crash must run no cleanup. A graceful crash must run cleanup. Either way, the process restarts after a delay chosen by the `ChoiceSource`, and in-memory state is lost while durable state survives.

asyncio has no notion of process, and cancelling a task always runs its `finally` blocks. A coroutine that is garbage-collected while suspended is closed, which *also* runs its `finally` blocks, at whatever moment the collector chooses.

## Decision

- A context variable, `CURRENT_PROCESS`, holds the process's current `Incarnation`. A process's root task runs in a fresh `contextvars.Context` with that variable set. Every task, callback, timer and future done-callback created by the process inherits the context, so ownership needs no bookkeeping in user code.
- **kill:** the incarnation is marked `killed`. From then on, `SimEventLoop` checks each ready handle's context (`Handle.get_context()`, a public API) and drops handles that belong to a killed incarnation. Nothing the process scheduled ever runs again, including task steps, timers and wake-ups. Its pending tasks are kept alive in a "zombie" list until the end of the run, so that garbage collection cannot run their cleanup mid-run. After the run they are closed quietly. The check is enabled only once a kill has happened, so runs without kills pay nothing for it.
- **graceful:** every task of the incarnation is cancelled, oldest first, so cleanup runs.
- **restart:** `factory()` is called again in a new context (a new incarnation with a new pid) after `choices.latency("process.<name>.restart_delay", ...)`.
- **crash points inside the process:** `crash_current_process()` crashes the caller's own process and then awaits a future that never resolves. With kill, execution stops exactly at that point. With graceful, the caller receives `CancelledError` there. The I/O layer (ADR-0005) uses this for `crash_before_effect` and `crash_after_effect_before_response`.
- A process whose root task returns normally is no longer running and cannot be crashed.

## Alternatives considered

- **Cancel tasks and suppress side effects in `finally`.** That is impossible in general, so it would not be kill -9. Rejected.
- **Close the coroutines immediately.** That also runs `finally` blocks, and `await` inside them raises. Rejected.
- **A separate event loop per process.** That breaks shared-durable-state semantics and the single ordered ready queue (ADR-0001). Rejected.

## Consequences

- Objects shared in memory between processes are a modelling error: a process can only safely share durable simulated state (DB, KV, queue). The simulated infrastructure enforces this by construction.
- Futures that belong to another process and wait on a killed process's work stay pending. The simulated I/O layer (ADR-0005) must fail such operations explicitly, for example as a connection reset or a response lost.
- Zombie coroutines' `finally` blocks run after the run, against discarded state. They are not part of the trace.
