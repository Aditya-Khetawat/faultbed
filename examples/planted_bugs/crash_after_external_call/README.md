# Crash after an external call repeats it

**The bug.** A billing worker charges each pending order and then marks it paid. If the process crashes after the charge succeeded but before the update commits, the restarted worker charges again.

**Scenario** (`scenario.py`). The worker is a simulated process that may crash at DB operations (before or after the effect) and right after an HTTP call took effect. It restarts after a chosen delay; the database survives.

**Invariant.** `at_most_once("charge:order-N")` for both orders; liveness: all orders end up paid (`wait_until`).

**The fix** (`fixed.py`). An idempotency key derived from the order id makes the repeated charge harmless. (Marking the order paid can still be lost in a crash.)

Run it:

```
uv run pytest tests/planted -k crash_after_external_call
```
