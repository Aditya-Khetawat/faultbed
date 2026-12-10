Thanks for running it on PostgreSQL. That's the case I couldn't check. Both of your changes make sense, and the separate flag was the right call: I opened #1703 with it, and credited you there.

I checked it in the simulator I used to find this before writing the tests. Unpatched, 645 of 3,000 seeded runs fail. With the flag, none of the 3,000 runs or 3 searches of 1,000 examples fail. Without the flag's `is_set()` check, 17 of 3,000 still fail: the lock holder finishes while the last fetch is in flight. Your insert case, simulated: the earlier sketch kept the worker alive until the inserts stopped, at 6.0 s, and the flag version exits after its one job, at 0.2 s, the same as main.

The PR adds a test for each case: one fails on main, one if the flag check is dropped, and one if the loop waits on `_new_job_event` instead.
