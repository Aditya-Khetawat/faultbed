# Double charge from a duplicate webhook

**The bug.** A `payment_intent.succeeded` webhook handler checks "have I processed this event?" and then inserts the charge and the processed marker. These are separate statements, each an `await`, so two deliveries of the same event can both pass the check before either records it.

**Scenario** (`scenario.py`). The provider delivers the event at least once (`duplicate=0.5`, and a duplicate can overlap the original). The handler runs on two simulated workers.

**Invariant.** `at_most_one_charge`, checked after every step that changes the database: `charges` holds at most one row for `pi_1`. At the end, exactly one.

**The fix** (`fixed.py`). Claim the event and insert the charge in one `immediate` transaction. `insert or ignore` on the primary key makes the claim atomic, so a second delivery affects 0 rows and stops.

Run it:

```
uv run pytest tests/planted -k double_charge_duplicate_webhook
```
