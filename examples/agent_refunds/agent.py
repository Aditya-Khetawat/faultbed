"""A refund-support agent: a plain OpenAI-SDK tool loop with crash-safe checkpoints.

It works through tickets. After every model turn and every tool result it checkpoints the
conversation, so a restarted process resumes where it stopped. The refund tool is
idempotent (keyed by the model's tool-call id, which is in the checkpoint), so a tool call
repeated after a crash cannot refund twice. Compare planted bug 8, which lacks the key.

Nothing here imports faultbed: the store, the refund function and the OpenAI client are
injected, so the same code runs in production, while recording a cassette, and inside a
faultbed simulation.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

import openai

TOOLS = [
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
Refund = Callable[..., Awaitable[str]]


class Store(Protocol):
    async def get(self, key: str, default: Any = None) -> Any: ...
    async def set(self, key: str, value: Any) -> None: ...


class MemoryStore:
    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    async def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    async def set(self, key: str, value: Any) -> None:
        self.data[key] = value


async def handle_ticket(
    client: openai.AsyncOpenAI,
    ticket: dict[str, str],
    *,
    refund: Refund,
    store: Store,
    model: str = "support-agent",
) -> str:
    key = f"checkpoint:{ticket['id']}"
    messages: list[dict[str, Any]] = await store.get(key) or [
        {"role": "user", "content": ticket["text"]}
    ]
    while True:
        last = messages[-1]
        if last["role"] == "assistant" and last.get("tool_calls"):
            answered = {m["tool_call_id"] for m in messages if m["role"] == "tool"}
            for call in last["tool_calls"]:
                if call["id"] not in answered:
                    args = json.loads(call["function"]["arguments"])
                    result = await refund(**args, idempotency_key=f"refund-{call['id']}")
                    messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
                    await store.set(key, messages)
            continue
        if last["role"] == "assistant":
            return str(last.get("content") or "")
        completion = await client.chat.completions.create(
            model=model,
            messages=messages,
            tools=TOOLS,  # type: ignore[arg-type]
        )
        messages.append(completion.choices[0].message.model_dump(exclude_none=True))
        await store.set(key, messages)


async def run_agent(
    client: openai.AsyncOpenAI,
    tickets: list[dict[str, str]],
    *,
    refund: Refund,
    store: Store,
    model: str = "support-agent",
) -> dict[str, str]:
    answers: dict[str, str] = {}
    for ticket in tickets:
        answers[ticket["id"]] = await store.get(f"answer:{ticket['id']}") or await handle_ticket(
            client, ticket, refund=refund, store=store, model=model
        )
        await store.set(f"answer:{ticket['id']}", answers[ticket["id"]])
    return answers
