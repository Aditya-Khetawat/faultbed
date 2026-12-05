# Overselling the last item

**The bug.** Check-then-act across workers: read `stock`, and if it is positive, insert an order and decrement. Two buyers on different workers both see `stock = 1`.

**Scenario** (`scenario.py`). One item in stock; three buyers at once, two workers.

**Invariant.** `never_oversold`, after every step: orders <= 1. At the end, one 200 and two 409s.

**The fix** (`fixed.py`). Reserve with `update ... set stock = stock - 1 where stock > 0` and check `rowcount`, inside one transaction with the order insert.

Run it:

```
uv run pytest tests/planted -k oversell_inventory
```
