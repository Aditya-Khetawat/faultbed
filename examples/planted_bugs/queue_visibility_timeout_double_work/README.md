# Slow processing outlives the visibility timeout

**The bug.** Queue consumers receive a message, render an invoice (slow), send it and ack. When rendering takes longer than the queue's 30 s visibility timeout, the message becomes visible again, a second consumer picks it up, and the customer gets two invoices.

**Scenario** (`scenario.py`). Three messages, two consumer processes, rendering time 1–50 s (a simulated choice). No faults are injected: the queue's at-least-once semantics are enough.

**Invariant.** `at_most_once("invoice:o-N")` for each order, after every step. Liveness: the queue drains.

**The fix** (`fixed.py`). A heartbeat task extends the message's visibility every 10 s while it is being processed. (Making the invoice idempotent per order is the other standard fix.)

Run it:

```
uv run pytest tests/planted -k queue_visibility_timeout_double_work
```
