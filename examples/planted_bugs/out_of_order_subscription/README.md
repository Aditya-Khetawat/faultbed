# Out-of-order subscription events regress state

**The bug.** The handler stores whatever `status` the event carries. A `subscription.created` (`incomplete`) that arrives after `subscription.updated` (`active`) overwrites the newer state.

**Scenario** (`scenario.py`). The provider emits *created* and, 1 s later, *updated*. Deliveries can be held back (`reorder=0.4`), so the second event may arrive first.

**Invariant.** `converges_to` at quiescence: the local status equals the provider's current status (`GET /objects/sub_1` on the simulated provider).

**The fix** (`fixed.py`). Treat events as notifications: re-fetch the subscription from the provider and store that. Any arrival order converges to the latest state.

Run it:

```
uv run pytest tests/planted -k out_of_order_subscription
```
