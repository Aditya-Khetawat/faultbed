"""Scenario: an agent works through refund tickets; it may crash at any I/O and resumes
from its checkpoint. The model is a ScriptedModel: no API key, no network."""

from __future__ import annotations

import json
import re
from types import ModuleType
from typing import Any

import httpx

from faultbed import Sim, SimConfig, at_most_once
from faultbed.faults import Faults, HttpFaults, IOFaults
from faultbed.llm import ModelRequest, Reply, ScriptedModel

CONFIG = SimConfig(
    faults=Faults(
        http=HttpFaults(crash_after_effect=0.15),
        kv=IOFaults(crash_before_effect=0.03),
    )
)
TICKETS = [
    {"id": "t-1", "text": "Please refund order o-1 (amount 25)."},
    {"id": "t-2", "text": "Refund order o-2, amount 40, it arrived broken."},
]


def support_policy(req: ModelRequest) -> Reply:
    """Refund the order named in the ticket once, then confirm."""
    if req.called("send_refund"):
        return Reply.text(f"Done: refund {req.result_of('send_refund')} issued.")
    match = re.search(r"order (o-\d+).*?amount (\d+)", req.user_text())
    assert match, req.user_text()
    return Reply.tool("send_refund", order_id=match.group(1), amount=int(match.group(2)))


def install_refunds_api(sim: Sim) -> None:
    refunds: dict[str, dict[str, Any]] = {}
    by_key: dict[str, dict[str, Any]] = {}

    async def api(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        key = request.headers.get("idempotency-key")
        if key and key in by_key:
            return httpx.Response(200, json=by_key[key])
        refund = {"id": f"re_{len(refunds) + 1}", "order": body["order"], "amount": body["amount"]}
        refunds[refund["id"]] = refund
        if key:
            by_key[key] = refund
        sim.effect(f"refund:{body['order']}", refund=refund["id"])
        return httpx.Response(200, json=refund)

    sim.http.route("refunds.sim", api)


def make_main(impl: ModuleType) -> Any:
    async def main(sim: Sim) -> None:
        install_refunds_api(sim)
        sim.http.route("api.openai.com", ScriptedModel(support_policy, name="support"))
        for ticket in TICKETS:
            order = re.search(r"o-\d+", ticket["text"]).group(0)  # type: ignore[union-attr]
            sim.invariant(at_most_once(f"refund:{order}"))
        sim.process("support-agent", impl.make_agent(sim, TICKETS))

        def all_done() -> bool:
            return all(sim.kv.peek(f"done:{t['id']}") for t in TICKETS)

        await sim.wait_until(all_done, timeout=600)

    return main
