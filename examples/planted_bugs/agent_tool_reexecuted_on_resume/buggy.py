"""A support agent that issues refunds through tools: BUGGY.

A plain OpenAI-SDK tool loop. After every model turn and every tool result the
conversation is checkpointed to durable storage, so the agent can resume after a crash.

The bug: the tool call and its checkpoint are not atomic. If the process dies after the
refund API has applied the refund but before the tool result is checkpointed, the resumed
agent finds the assistant's tool call without a result and executes it again: a second
refund.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import openai

from faultbed import Sim

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "send_refund",
            "description": "Refund an order",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string"}, "amount": {"type": "integer"}},
            },
        },
    }
]
REFUNDS_API = "http://refunds.sim"


def refund_headers(call_id: str) -> dict[str, str]:
    return {}


async def send_refund(order_id: str, amount: int, *, call_id: str) -> str:
    async with httpx.AsyncClient(base_url=REFUNDS_API, timeout=30) as api:
        r = await api.post(
            "/refunds", json={"order": order_id, "amount": amount}, headers=refund_headers(call_id)
        )
        return str(r.raise_for_status().json()["id"])


async def handle_ticket(sim: Sim, client: openai.AsyncOpenAI, ticket: dict[str, Any]) -> None:
    key = f"checkpoint:{ticket['id']}"
    messages: list[dict[str, Any]] = await sim.kv.get(key) or [
        {"role": "user", "content": ticket["text"]}
    ]
    while True:
        last = messages[-1]
        if last["role"] == "assistant" and last.get("tool_calls"):
            answered = {m["tool_call_id"] for m in messages if m["role"] == "tool"}
            for call in last["tool_calls"]:
                if call["id"] in answered:
                    continue
                args = json.loads(call["function"]["arguments"])
                result = await send_refund(**args, call_id=call["id"])
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
                await sim.kv.set(key, messages)  # checkpoint the tool result
            continue
        if last["role"] == "assistant":
            return  # final answer given
        completion = await client.chat.completions.create(
            model="support-agent",
            messages=messages,  # type: ignore[arg-type]
            tools=TOOLS,  # type: ignore[arg-type]
        )
        messages.append(completion.choices[0].message.model_dump(exclude_none=True))
        await sim.kv.set(key, messages)  # checkpoint the model turn


def make_agent(sim: Sim, tickets: list[dict[str, Any]]) -> Any:
    async def agent() -> None:
        client = openai.AsyncOpenAI(api_key="sim")
        for ticket in tickets:
            if await sim.kv.get(f"done:{ticket['id']}"):
                continue
            await handle_ticket(sim, client, ticket)
            await sim.kv.set(f"done:{ticket['id']}", True)

    return agent
