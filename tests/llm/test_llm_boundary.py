"""The LLM and tool boundary (M4): ScriptedModel with the real SDKs, cassettes, @tool."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import anthropic
import httpx
import openai
import pytest

import faultbed
from faultbed import Sim, at_most_once, check_determinism, simulate
from faultbed.llm import Cassette, CassetteTransport, ModelRequest, Reply, ScriptedModel, recording

if TYPE_CHECKING:
    from pathlib import Path

TOOLS_OPENAI = [
    {
        "type": "function",
        "function": {
            "name": "lookup_order",
            "description": "Look up an order",
            "parameters": {"type": "object", "properties": {"order_id": {"type": "string"}}},
        },
    }
]
TOOLS_ANTHROPIC = [
    {
        "name": "lookup_order",
        "description": "Look up an order",
        "input_schema": {"type": "object", "properties": {"order_id": {"type": "string"}}},
    }
]


def policy(req: ModelRequest) -> Reply:
    if not req.called("lookup_order"):
        return Reply.tool("lookup_order", order_id="o-1")
    return Reply.text(f"Order status: {req.result_of('lookup_order')}")


async def openai_loop(stream: bool = False) -> str:
    client = openai.AsyncOpenAI(api_key="test")
    messages: list[dict[str, Any]] = [{"role": "user", "content": "Where is my order?"}]
    for _ in range(4):
        if stream:
            async with client.chat.completions.stream(
                model="gpt-sim",
                messages=messages,
                tools=TOOLS_OPENAI,  # type: ignore[arg-type]
            ) as s:
                async for _event in s:
                    pass
                completion = await s.get_final_completion()
        else:
            completion = await client.chat.completions.create(
                model="gpt-sim",
                messages=messages,
                tools=TOOLS_OPENAI,  # type: ignore[arg-type]
            )
        msg = completion.choices[0].message
        if not msg.tool_calls:
            return msg.content or ""
        messages.append(msg.model_dump(exclude_none=True))
        for call in msg.tool_calls:
            args = json.loads(call.function.arguments)  # type: ignore[union-attr]
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": f"shipped ({args['order_id']})",
                }
            )
    raise AssertionError("no final answer")


async def anthropic_loop(stream: bool = False) -> str:
    client = anthropic.AsyncAnthropic(api_key="test")
    messages: list[dict[str, Any]] = [{"role": "user", "content": "Where is my order?"}]
    for _ in range(4):
        if stream:
            async with client.messages.stream(
                model="claude-sim",
                max_tokens=100,
                messages=messages,
                tools=TOOLS_ANTHROPIC,  # type: ignore[arg-type]
            ) as s:
                msg = await s.get_final_message()
        else:
            msg = await client.messages.create(
                model="claude-sim",
                max_tokens=100,
                messages=messages,
                tools=TOOLS_ANTHROPIC,  # type: ignore[arg-type]
            )
        uses = [b for b in msg.content if b.type == "tool_use"]
        if not uses:
            return "".join(b.text for b in msg.content if b.type == "text")
        messages.append({"role": "assistant", "content": [b.model_dump() for b in msg.content]})
        messages.append(
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": u.id,
                        "content": f"shipped ({u.input['order_id']})",
                    }  # type: ignore[index]
                    for u in uses
                ],
            }
        )
    raise AssertionError("no final answer")


# --- ScriptedModel with the unmodified SDKs -------------------------------------------------


@pytest.mark.parametrize("stream", [False, True])
def test_scripted_model_drives_the_openai_sdk(stream: bool) -> None:
    async def main(sim: Sim) -> str:
        sim.http.route("api.openai.com", ScriptedModel(policy))
        return await openai_loop(stream)

    result = simulate(main)
    assert result.ok, result.failure
    assert result.value == "Order status: shipped (o-1)"


@pytest.mark.parametrize("stream", [False, True])
def test_scripted_model_drives_the_anthropic_sdk(stream: bool) -> None:
    async def main(sim: Sim) -> str:
        sim.http.route("api.anthropic.com", ScriptedModel(policy))
        return await anthropic_loop(stream)

    result = simulate(main)
    assert result.ok, result.failure
    assert result.value == "Order status: shipped (o-1)"


def test_tool_call_ids_depend_only_on_the_conversation() -> None:
    async def main(sim: Sim) -> list[str]:
        sim.http.route("api.openai.com", ScriptedModel(policy))
        client = openai.AsyncOpenAI(api_key="test")
        ids = []
        for _ in range(2):  # the same conversation twice: as if resumed from a checkpoint
            c = await client.chat.completions.create(
                model="m",
                messages=[{"role": "user", "content": "hi"}],
                tools=TOOLS_OPENAI,  # type: ignore[arg-type]
            )
            ids.append(c.choices[0].message.tool_calls[0].id)  # type: ignore[index]
        return ids

    a, b = simulate(main).value  # type: ignore[misc]
    assert a == b


def test_scripted_choices_explore_model_behaviour_and_stay_deterministic() -> None:
    def flaky(req: ModelRequest) -> Reply:
        if req.choose("double_call", 2):
            return Reply.tools(
                ("lookup_order", {"order_id": "o-1"}), ("lookup_order", {"order_id": "o-1"})
            )
        return policy(req)

    async def main(sim: Sim) -> int:
        model = ScriptedModel(flaky)
        sim.http.route("api.openai.com", model)
        await openai_loop()
        return sum(len(r.tool_calls) for _, _, r in model.log)

    counts = {simulate(main, seed=s).value for s in range(20)}
    assert counts == {1, 2, 3} or len(counts) > 1
    assert check_determinism(main, runs=20, seed=5).ok


# --- @tool --------------------------------------------------------------------------------------


def test_tool_records_calls_and_effects_for_invariants() -> None:
    @faultbed.tool(effect="refund:{order_id}")
    async def send_refund(order_id: str, amount: int = 5) -> str:
        return f"refunded {amount}"

    async def main(sim: Sim) -> list[Any]:
        sim.invariant(at_most_once("refund:o-1"))
        await send_refund("o-1")
        await send_refund("o-2", amount=7)
        await send_refund("o-1")  # violates at_most_once
        return []

    result = simulate(main)
    assert result.failure is not None
    assert result.failure.invariant == "at_most_once(refund:o-1)"
    calls = [e for e in result.trace.events if e["kind"] == "tool.call"]
    assert [c["arguments"] for c in calls] == [
        {"order_id": "o-1", "amount": 5},
        {"order_id": "o-2", "amount": 7},
        {"order_id": "o-1", "amount": 5},
    ]


def test_tool_outside_a_simulation_is_a_plain_function() -> None:
    @faultbed.tool(effect="x:{v}")
    def double(v: int) -> int:
        return v * 2

    assert double(4) == 8


def test_tool_errors_record_no_effect() -> None:
    @faultbed.tool(effect="charge:{v}")
    async def boom(v: int) -> None:
        raise ValueError("declined")

    async def main(sim: Sim) -> tuple[int, str | None]:
        with pytest.raises(ValueError, match="declined"):
            await boom(1)
        return sim.effects["charge:1"], sim.tool_calls[0].error

    assert simulate(main).value == (0, "ValueError")


# --- cassettes --------------------------------------------------------------------------------


def record_fixture(path: Path) -> Cassette:
    """Record the OpenAI agent loop against a ScriptedModel, outside any simulation."""
    import asyncio

    with recording(path, hosts=["api.openai.com"], upstream=ScriptedModel(policy)) as cassette:
        asyncio.run(openai_loop())
    return cassette


def test_record_then_replay_offline_with_an_identical_trace(tmp_path: Path) -> None:
    path = tmp_path / "loop.json"
    recorded = record_fixture(path)
    assert len(recorded.interactions) == 2
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["interactions"][0]["request"]["url"] == "https://api.openai.com/v1/chat/completions"

    cassette = Cassette.load(path, mode="strict")

    async def main(sim: Sim) -> str:
        sim.http.route("api.openai.com", cassette)
        return await openai_loop()

    first = simulate(main)
    assert first.ok, first.failure
    assert first.value == "Order status: shipped (o-1)"
    assert [e["kind"] for e in first.trace.events].count("cassette.hit") == 2
    report = check_determinism(main, runs=30, seed=0)
    assert report.ok, report


def test_strict_miss_fails_and_replay_mode_falls_back(tmp_path: Path) -> None:
    path = tmp_path / "loop.json"
    record_fixture(path)

    def other(req: ModelRequest) -> Reply:
        return Reply.text("fallback answer")

    async def different(sim: Sim, cassette: Cassette) -> str:
        sim.http.route("api.openai.com", cassette)
        c = await openai.AsyncOpenAI(api_key="t").chat.completions.create(
            model="gpt-sim", messages=[{"role": "user", "content": "something new"}]
        )
        return c.choices[0].message.content or ""

    strict = Cassette.load(path, mode="strict")
    result = simulate(lambda sim: different(sim, strict))
    assert result.failure is not None
    assert result.failure.kind == "config"
    assert "cassette miss" in result.failure.message

    replay = Cassette.load(path, mode="replay", fallback=ScriptedModel(other))
    assert simulate(lambda sim: different(sim, replay)).value == "fallback answer"


def test_volatile_fields_and_occurrence_index(tmp_path: Path) -> None:
    from faultbed.llm.cassette import Interaction, canonical_body

    body = json.dumps({"model": "m", "user": "u-123", "messages": []}).encode()
    assert canonical_body(body, ("user",)) == '{"messages":[],"model":"m"}'
    key_body = canonical_body(body, ("user",))
    cassette = Cassette(
        [
            Interaction("POST", "https://x/v1/m", key_body, 200, {}, [(0.1, "first")]),
            Interaction("POST", "https://x/v1/m", key_body, 200, {}, [(0.1, "second")]),
        ],
        volatile=("user",),
    )
    other_user = json.dumps({"model": "m", "user": "u-999", "messages": []}).encode()
    got = [cassette.find("POST", "https://x/v1/m", other_user) for _ in range(3)]
    assert [g.content() if g else None for g in got] == [b"first", b"second", None]


def test_streamed_chunks_replay_with_virtual_time_gaps(tmp_path: Path) -> None:
    from faultbed.llm.cassette import Interaction

    sse = [(0.5, 'data: {"a": 1}\n\n'), (1.25, 'data: {"a": 2}\n\n'), (0.25, "data: [DONE]\n\n")]
    cassette = Cassette(
        [
            Interaction(
                "GET", "http://llm.sim/stream", "", 200, {"content-type": "text/event-stream"}, sse
            )
        ]
    )

    async def main(sim: Sim) -> list[tuple[float, str]]:
        seen = []
        async with (
            httpx.AsyncClient(transport=CassetteTransport(cassette)) as client,
            client.stream("GET", "http://llm.sim/stream") as r,
        ):
            async for chunk in r.aiter_text():
                seen.append((round(sim.now, 3), chunk.strip()))
        return seen

    assert simulate(main).value == [
        (0.5, 'data: {"a": 1}'),
        (1.75, 'data: {"a": 2}'),
        (2.0, "data: [DONE]"),
    ]


def test_recording_real_streams_keeps_chunk_timing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real-network path, with the network replaced by a fake streaming transport."""
    import asyncio

    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> Any:
            for part in (b"data: 1\n\n", b"data: 2\n\n"):
                await asyncio.sleep(0.05)
                yield part

    async def fake_network(self: Any, request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": "text/event-stream", "date": "x"}, stream=SlowStream()
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fake_network)

    async def call() -> str:
        async with httpx.AsyncClient() as client:
            return (await client.post("https://api.example.com/v1/x", json={"q": 1})).text

    with recording(tmp_path / "s.json") as cassette:
        text = asyncio.run(call())
    assert text == "data: 1\n\ndata: 2\n\n"
    (interaction,) = cassette.interactions
    assert [c for _, c in interaction.chunks] == ["data: 1\n\n", "data: 2\n\n"]
    assert all(gap >= 0.04 for gap, _ in interaction.chunks)
    assert interaction.headers == {"content-type": "text/event-stream"}
