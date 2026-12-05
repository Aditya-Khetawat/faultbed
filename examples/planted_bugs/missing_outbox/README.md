# Email sent from inside a transaction that rolls back

**The bug.** Signup inserts the user and sends the welcome email *inside* the transaction, before commit. If the worker crashes before the commit, the user is rolled back, but the email has gone out.

**Scenario** (`scenario.py`). Two signups; the API worker may crash at DB operations. A user whose request fails does not retry.

**Invariant.** At quiescence, every welcome email went to a user who exists (`no_email_without_a_user`).

**The fix** (`fixed.py`). A transactional outbox: the user and an outbox row commit together, and a relay process sends emails for committed rows only (at-least-once, but never for a ghost user).

Run it:

```
uv run pytest tests/planted -k missing_outbox
```
