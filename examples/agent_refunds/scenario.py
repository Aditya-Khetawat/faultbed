"""The refund agent inside faultbed: offline replay from the cassette, or exploration.

replay_main      the model is the recorded cassette (strict): an exact offline replay
explore_main     the model is a ScriptedModel; the agent may crash at any I/O
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import httpx
import openai

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from agent import run_agent  # noqa: E402
from policy import TICKETS, support_policy  # noqa: E402

from faultbed import Sim, SimConfig, at_most_once  # noqa: E402
from faultbed.faults import Faults, HttpFaults, IOFaults  # noqa: E402
from faultbed.llm import Cassette, ScriptedModel  # noqa: E402

CASSETTE = HERE / "cassettes" / "refunds.json"
EXPLORE = SimConfig(
    faults=Faults(http=HttpFaults(crash_after_effect=0.15), kv=IOFaults(crash_before_effect=0.03))
)


def refunds_api(sim: Sim) -> Any:
    by_key: dict[str, str] = {}

    async def api(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        key = request.headers["idempotency-key"]
        if key not in by_key:
            by_key[key] = f"re_{len(by_key) + 1}"
            sim.effect(f"refund:{body['order']}", refund=by_key[key])
        return httpx.Response(200, json={"id": by_key[key]})

    async def refund(order_id: str, amount: int, *, idempotency_key: str) -> str:
        async with httpx.AsyncClient(base_url="http://refunds.sim", timeout=30) as client:
            r = await client.post(
                "/refunds",
                json={"order": order_id, "amount": amount},
                headers={"Idempotency-Key": idempotency_key},
            )
            return str(r.raise_for_status().json()["id"])

    sim.http.route("refunds.sim", api)
    return refund


async def _run(sim: Sim, model_target: Any) -> dict[str, str]:
    sim.http.route("api.openai.com", model_target)
    refund = refunds_api(sim)
    for ticket in TICKETS:
        order = re.search(r"o-\d+", ticket["text"]).group(0)  # type: ignore[union-attr]
        sim.invariant(at_most_once(f"refund:{order}"))
    answers: dict[str, str] = {}

    async def agent() -> None:
        client = openai.AsyncOpenAI(api_key="sim")
        answers.update(await run_agent(client, TICKETS, refund=refund, store=sim.kv))

    sim.process("support-agent", agent)
    await sim.wait_until(lambda: len(answers) == len(TICKETS), timeout=600)
    return answers


_cassette: Cassette | None = None


async def replay_main(sim: Sim) -> dict[str, str]:
    global _cassette
    if _cassette is None:
        _cassette = Cassette.load(CASSETTE, mode="strict")
    return await _run(sim, _cassette)


async def explore_main(sim: Sim) -> dict[str, str]:
    return await _run(sim, ScriptedModel(support_policy, name="support"))
