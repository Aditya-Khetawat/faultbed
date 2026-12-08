# Planted bugs

Each directory holds a small service with a classic timing bug (`buggy.py`), the corrected version (`fixed.py`), a faultbed scenario with invariants (`scenario.py`) and a README. `tests/planted/test_planted_bugs.py` requires every buggy version to be found by a seed sweep, and every fixed version to pass the full budget (the false-positive check). `_fake_payments.py` is a fake payment provider shared by two of the scenarios.

All ten bugs from the brief are here: 1–7 (webhooks, races, retries, crashes, outbox), 8 (an agent re-executing a tool on resume, explored with a `ScriptedModel`), 9 (a lock leaked on cancellation) and 10 (work outliving a queue's visibility timeout).

To watch one bug being found, shrunk and replayed, without pytest:

```
python examples/planted_bugs/run.py                                  # list the bugs
python examples/planted_bugs/run.py lost_update_counter              # search the buggy version
python examples/planted_bugs/run.py lost_update_counter --replay .faultbed/failures/<artifact>.json
python examples/planted_bugs/run.py lost_update_counter --fixed      # the fixed version passes
```
