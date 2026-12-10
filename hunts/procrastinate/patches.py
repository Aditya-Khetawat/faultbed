"""Worker patches for procrastinate 3.12.0 (identical to main de0a2c0 in these lines)."""

from __future__ import annotations

import asyncio
from typing import Any

from procrastinate import utils as _utils
from procrastinate import worker as _worker

_original_fetch = _worker.Worker._fetch_and_process_jobs
_original_fetch_job = _worker.Worker._fetch_job
_original_process = _worker.Worker._process_job


def _released(self: Any) -> asyncio.Event:
    ev = self.__dict__.get("_lock_released")
    if ev is None:
        ev = self.__dict__["_lock_released"] = asyncio.Event()
    return ev


def install(mode: str) -> None:
    if mode == "0":
        return
    if mode == "1":

        async def sketch(self: Any) -> None:
            await _original_fetch(self)
            if not self.wait:
                while not self._stop_event.is_set() and (
                    self._new_job_event.is_set()
                    or any(ctx.job.lock for ctx in self._running_jobs.values())
                ):
                    await _utils.wait_any(self._new_job_event.wait(), self._stop_event.wait())
                    if self._stop_event.is_set():
                        break
                    await _original_fetch(self)

        _worker.Worker._fetch_and_process_jobs = sketch
        return
    assert mode in ("2", "3"), mode
    check_flag = mode == "2"  # mode 3: no flag check, to show the harness sees the race

    # Cleared right before each fetch query, next to `_new_job_event.clear()`.
    async def fetch_job(self: Any) -> Any:
        _released(self).clear()
        return await _original_fetch_job(self)

    # Set in a done callback registered after on_job_complete, so it runs right after it.
    async def process_job(self: Any, context: Any) -> Any:
        if context.job.lock is not None:
            asyncio.current_task().add_done_callback(lambda _t: _released(self).set())
        return await _original_process(self, context)

    async def refined(self: Any) -> None:
        await _original_fetch(self)
        if not self.wait:
            while not self._stop_event.is_set() and (
                (check_flag and _released(self).is_set())
                or any(ctx.job.lock is not None for ctx in self._running_jobs.values())
            ):
                await _utils.wait_any(_released(self).wait(), self._stop_event.wait())
                await _original_fetch(self)

    _worker.Worker._fetch_job = fetch_job
    _worker.Worker._process_job = process_job
    _worker.Worker._fetch_and_process_jobs = refined
