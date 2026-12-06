# A lock leaked on cancellation

**The bug.** Report jobs serialise on a distributed lock (`kv.set_if_absent`). A job does its work under `asyncio.timeout(5)` and releases the lock afterwards, but only on the success path. When the timeout cancels slow work, the release is skipped, and every later job waits for the lock forever.

**Scenario** (`scenario.py`). Two worker processes build four reports each. The work time is a simulated choice (0.5–8 s), so some jobs exceed the 5 s timeout. No faults are injected: the bug is in the cancellation path.

**Invariant.** Liveness: every report is finished (built or timed out) within 120 virtual seconds (`sim.wait_until`; 8 jobs of at most 8 s need at most 64).

**The fix** (`fixed.py`). Release the lock in `finally`, and give it a TTL so that a crashed holder cannot keep it forever.

Run it:

```
uv run pytest tests/planted -k lock_leak_on_cancel
```
