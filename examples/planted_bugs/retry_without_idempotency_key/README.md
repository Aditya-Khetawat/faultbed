# Retry without an idempotency key

**The bug.** The checkout retries a charge when the request times out (2 s). The payment provider is sometimes slower than that (0.1–4 s), and the timed-out request still completes on its side, so the retry charges again.

**Scenario** (`scenario.py`). A fake payment provider (`../_fake_payments.py`) whose processing time is a simulated choice. Like real providers, it honours an `Idempotency-Key` header.

**Invariant.** `at_most_once("charge:order-1")` on every step, and `exactly_once` at quiescence.

**The fix** (`fixed.py`). Send the same `Idempotency-Key` on every attempt for the order.

Run it:

```
uv run pytest tests/planted -k retry_without_idempotency_key
```
