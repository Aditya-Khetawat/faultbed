# Planted bugs

Each directory holds a small service with a classic timing bug (`buggy.py`), the corrected version (`fixed.py`), a faultbed scenario with invariants (`scenario.py`) and a README. `tests/planted/test_planted_bugs.py` requires every buggy version to be found by a seed sweep, and every fixed version to pass the full budget (the false-positive check). `_fake_payments.py` is a fake payment provider shared by two of the scenarios.

Bugs 8–10 (agent resume, lock leak on cancel, queue visibility timeout) arrive in M4.
