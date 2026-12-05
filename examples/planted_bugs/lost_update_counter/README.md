# Lost update on a balance

**The bug.** The deposit endpoint reads the balance, adds in Python, and writes the result back. Between the read and the write there is an `await`, so concurrent deposits overwrite each other.

**Scenario** (`scenario.py`). Three clients deposit 10, 20 and 30 concurrently through two workers. Latency only; no crashes.

**Invariant.** At the end, the balance is 100 + 60.

**The fix** (`fixed.py`). `update accounts set balance = balance + ?`: the database does the read-modify-write atomically.

Run it:

```
uv run pytest tests/planted -k lost_update_counter
```
