"""The same reproduction against real PostgreSQL (UNTESTED here: no Postgres was available).

pip install "procrastinate[psycopg]==3.12.0"
export PROCRASTINATE_DSN=postgresql://user:pass@localhost/procrastinate_test
procrastinate --app=procrastinate_one_shot_lock_postgres.app schema --apply
python procrastinate_one_shot_lock_postgres.py
"""

import asyncio
import os

import procrastinate

app = procrastinate.App(
    connector=procrastinate.PsycopgConnector(conninfo=os.environ["PROCRASTINATE_DSN"])
)


@app.task(queue="q")
async def work(i: int) -> None:
    await asyncio.sleep(0.5)


async def main() -> None:
    async with app.open_async():
        ids = [await work.configure(lock="shared").defer_async(i=i) for i in range(3)]
        await app.run_worker_async(queues=["q"], concurrency=2, wait=False, listen_notify=False)
        for job_id in ids:
            status = await app.job_manager.get_job_status_async(job_id)
            print(job_id, status)  # expected: all succeeded; observed in-memory: 2 left 'todo'


if __name__ == "__main__":
    asyncio.run(main())
