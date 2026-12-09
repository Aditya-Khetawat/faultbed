# ADR-0002: Virtual wall-clock time through time-machine; monotonic clocks patched by faultbed

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

While a simulation runs, all time sources must follow the virtual clock ([design goals](../design-goals.md#time)): `time.time`, `time.monotonic`, `time.perf_counter`, `datetime.datetime.now/utcnow`, `datetime.date.today` and `asyncio.sleep`. Two facts make this harder than replacing module attributes:

1. Application code often binds these names at import time (`from time import time`, `from datetime import datetime`). Replacing `time.time` in the module does not affect a reference captured earlier.
2. `datetime.datetime` is a C type. Its `now()` cannot be replaced with `setattr`.

[time-machine](https://github.com/adamchainz/time-machine) (one of the three runtime dependencies) patches the underlying C functions. Captured references and `datetime.now()` are therefore covered. We evaluated version 3.6.0:

- It mocks `time.time`, `time.time_ns`, `time.gmtime`, `time.localtime`, `time.strftime`, `time.clock_gettime(CLOCK_REALTIME)`, `datetime.datetime.now/utcnow/today` and `datetime.date.today`. It also makes `uuid.uuid1` use the mocked time.
- It **does not** mock `time.monotonic` or `time.perf_counter`, on purpose.
- With `tick=False`, `Traveller.shift()` costs about 0.3 µs and `move_to()` about 0.7 µs (measured locally). That is cheap enough to call on every virtual clock advance.
- It can set `TZ` from a `ZoneInfo` destination, but only on platforms with `time.tzset` (not Windows).

## Decision

- **Wall-clock time:** for the duration of a run, start `time_machine.travel(epoch, tick=False)`. The default epoch is 2025-01-01T00:00:00Z. On every virtual clock advance, `shift()` it so that wall time is exactly `epoch + virtual_time` (we track nanoseconds and shift by the exact difference). Where `ZoneInfo("UTC")` is available and the platform has `tzset`, travel with that zone, so naive local-time functions also see UTC.
- **Monotonic clocks:** faultbed replaces the module attributes `time.monotonic`, `time.monotonic_ns`, `time.perf_counter` and `time.perf_counter_ns` with functions that return `MONOTONIC_BASE + virtual_time`, and restores them afterwards.
- `asyncio`'s own timing goes through `loop.time()`, which is already virtual.

## Alternatives considered

- **Patch everything ourselves.** We could not patch `datetime.now()` or captured `from time import time` references without a C extension. Rejected.
- **freezegun.** It replaces `datetime` classes in every loaded module by scanning `sys.modules`. That is slow per call and breaks `isinstance` checks against the real classes. Rejected.
- **Only patch what time-machine patches.** Monotonic clocks drive timeouts, rate limiters and retry back-off in application code, so leaving them real would make runs nondeterministic. Rejected.

## Consequences

- A reference to `time.monotonic` or `time.perf_counter` captured *before* the simulation starts (`from time import monotonic`) keeps real time. `faultbed lint` flags these imports, and `docs/limitations.md` documents the limitation.
- Test frameworks that use `time.perf_counter` during a run (for example Hypothesis's deadline and draw timing) would see virtual time. `HypothesisChoices` therefore suspends the monotonic patch while it draws, and faultbed's search turns off Hypothesis deadlines.
- On Windows, naive local times (`datetime.now()` without `tz`, `time.localtime()`) use the machine's timezone. Replays on machines in different timezones can then differ for code that formats local times. This is documented as a limitation; prefer timezone-aware UTC.
- time-machine refuses to start while freezegun is active. A clear error is raised.
