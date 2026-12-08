"""Cookbook: an agent whose model calls a tool twice (docs/cookbook.md)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import openai

import faultbed
from faultbed import Sim, at_most_once
from faultbed.llm import ModelRequest, Reply, ScriptedModel

TOOLS: Any = [
    {
        "type": "function",
        "function": {
            "name": "send_refund",
            "description": "Refund an order",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string"}, "amount": {"type": "integer"}},
                "required": ["order_id", "amount"],
            },
        },
    }
]


# -- the agent: plain OpenAI SDK code, no faultbed imports needed ----------------------------


@faultbed.tool  # recorded in sim.tool_calls and the trace; a plain function outside a sim
async def send_refund(order_id: str, amount: int) -> str:
    async with httpx.AsyncClient(base_url="https://payments.example") as http:
        r = await http.post(
            "/refunds",
            json={"order": order_id, "amount": amount},
            # One refund per order, however many times the model asks for it.
            headers={"Idempotency-Key": f"refund-{order_id}"},
        )
        return str(r.raise_for_status().json()["id"])


async def run_agent(client: openai.AsyncOpenAI, ticket: str) -> str:
    messages: list[Any] = [{"role": "user", "content": ticket}]
    while True:
        completion = await client.chat.completions.create(
            model="support", messages=messages, tools=TOOLS
        )
        message = completion.choices[0].message
        messages.append(message.model_dump(exclude_none=True))
        if not message.tool_calls:
            return message.content or ""
        # Tool calls of one turn run in parallel, as most agent frameworks do.
        results = await asyncio.gather(
            *(send_refund(**json.loads(c.function.arguments)) for c in message.tool_calls)  # type: ignore[union-attr]
        )
        for call, result in zip(message.tool_calls, results, strict=True):
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result})


# -- the simulated world ---------------------------------------------------------------------


def support_model(req: ModelRequest) -> Reply:
    """Refund o-1 once, then confirm. Sometimes it asks for the same refund twice in one turn,
    as real models occasionally do: a choice faultbed explores."""
    if req.called("send_refund"):
        return Reply.text(f"Refund {req.result_of('send_refund')} issued.")
    call = ("send_refund", {"order_id": "o-1", "amount": 25})
    return Reply.tools(*[call] * (1 + req.choose("repeat_tool_call", 2)))


def payments_api(sim: Sim) -> Any:
    refunds: dict[str, str] = {}  # by idempotency key

    async def handle(request: httpx.Request) -> httpx.Response:
        key = request.headers["idempotency-key"]
        if key not in refunds:
            refunds[key] = f"re_{len(refunds) + 1}"
            sim.effect(f"refund:{json.loads(request.content)['order']}")  # money moved
        return httpx.Response(200, json={"id": refunds[key]})

    return handle


@faultbed.sim_test
async def test_an_order_is_refunded_at_most_once(sim: Sim) -> None:
    sim.http.route("api.openai.com", ScriptedModel(support_model, name="support"))
    sim.http.route("payments.example", payments_api(sim))
    sim.invariant(at_most_once("refund:o-1"))

    answer = await run_agent(openai.AsyncOpenAI(api_key="sim"), "Please refund order o-1.")
    assert answer.startswith("Refund re_1 issued"), answer
    assert all(c.name == "send_refund" for c in sim.tool_calls)
