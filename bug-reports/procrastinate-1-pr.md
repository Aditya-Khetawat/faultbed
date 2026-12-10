Title: Run jobs released by a lock before a one-shot worker stops

Closes #1701

A worker started with `wait=False` (`--one-shot`) and `concurrency > 1` can stop while jobs that share a lock are still `todo`. After the fetch loop finds nothing, the worker stops at once, so jobs skipped because one of its own running jobs held their lock never get fetched. @joshuavivo reproduced this on PostgreSQL 16.14: with `concurrency` 2, 3 or 4, 0 of 20 runs per value finished all three jobs.

The fix: in one-shot mode, after the fetch loop finds nothing, the worker keeps going while one of its running jobs holds a lock. It waits for that job to complete, then fetches again. A new `_lock_released_event` is set in `on_job_complete` for jobs with a lock and cleared before each fetch, next to `_new_job_event`. It covers a lock released while the last fetch is in flight: that fetch already saw the lock as taken, and the holder is no longer in `_running_jobs`.

The worker doesn't reuse `_new_job_event` for this, because `job_inserted` notifications also set it: a one-shot worker would then keep fetching for as long as inserts keep arriving. Thanks to @joshuavivo for finding that and suggesting the separate flag. A lock held by another worker's job doesn't keep the one-shot worker waiting, since only its own running jobs count.

Tests, next to the two tests from #1676:
- `test_worker_run_no_wait_fetches_job_released_by_lock` fails on main.
- `test_worker_run_no_wait_fetches_job_released_by_lock_during_fetch` fails if the loop doesn't check the event before waiting (the in-flight case).
- `test_worker_run_no_wait_stops_while_jobs_are_inserted` fails if the loop waits on `_new_job_event` instead.

I also checked it with [faultbed](https://github.com/Aditya-Khetawat/faultbed), the deterministic simulator I found the bug with: the real worker on the in-memory connector with simulated query latency, varying concurrency, retries, locks and aborts. With this branch, 0 of 3,000 seeded runs and 3 searches of about 1,000 examples each failed. On main, 645 of the 3,000 seeds fail.

#1697 changes the same lines in `_run_loop`. Whichever merges second will need a small rebase, and I'm happy to do it.

### Successful PR Checklist:
- [x] Tests
- [ ] Documentation
  - [x] (not applicable?) The docs already say a one-shot worker exits once all jobs are done.

#### PR label(s):
  - [x] Bugfix
