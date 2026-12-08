"""faultbed harness for openai/openai-agents-python (tested: 0.26.2).

The SDK runs unmodified; only the model is faked (a ScriptedModel on api.openai.com) and
model HTTP calls get faults (latency, 503s, lost responses: the openai client retries).
The scenario itself is drawn from simulated choices, so the search explores configurations
as well as timings: parallel tool calls, tool timeouts and their behaviour, the tool
concurrency limit, an input guardrail (parallel or blocking, tripping or not), streamed
runs and cancelling them.

Invariants (the SDK's guarantees, as we read them):
  1. each tool call the model issued executes its side effect at most once;
  2. no tool side effect happens after Runner.run has returned or raised, or after a
     streamed run was cancelled and its stream drained (no orphaned tool work);
  3. every request sent to the model is a valid conversation: each assistant tool call
     is answered by exactly one tool result before the next turn (the real API rejects
     anything else with a 400);
  4. no task exception goes unretrieved and no pending task is destroyed.
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import openai
from agents import (
    Agent,
    AgentsException,
    GuardrailFunctionOutput,
    ModelSettings,
    OpenAIChatCompletionsModel,
    RunConfig,
    RunContextWrapper,
    Runner,
    function_tool,
    input_guardrail,
    set_tracing_disabled,
)
from agents.run_config import ToolExecutionConfig
from agents.tool_context import ToolContext

from faultbed import Check, LatencyDist, Sim, SimConfig
from faultbed.faults import Faults, HttpFaults
from faultbed.llm import ModelRequest, Reply, ScriptedModel

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hunt_common import validate_conversation

set_tracing_disabled(True)

TOOL_LATENCY = LatencyDist.uniform(0.0, 3.0, steps=13)  # 0.25 s steps: ties are reachable
MODEL_LATENCY = LatencyDist.uniform(0.1, 2.0, steps=20)
CONFIG = SimConfig(
    faults=Faults(http=HttpFaults(error_5xx=0.08, response_lost=0.05)),
)
EXPECTED_ERRORS: tuple[type[BaseException], ...] = (AgentsException, openai.APIError)


@dataclass
class Observed:
    effects: dict[str, int] = field(default_factory=dict)
    late_effects: list[str] = field(default_factory=list)
    invalid_requests: list[str] = field(default_factory=list)
    loop_errors: list[str] = field(default_factory=list)
    run_ended_at: float | None = None
    outcome: str = ""

    def effect(self, sim: Sim, call_id: str, tool: str) -> None:
        self.effects[call_id] = self.effects.get(call_id, 0) + 1
        sim.effect(f"tool:{tool}:{call_id}")
        if self.run_ended_at is not None:
            self.late_effects.append(f"{tool} call {call_id} at t={sim.now:.3f}s")


def make_policy(obs: Observed, tool_names: list[str]) -> Any:
    def policy(req: ModelRequest) -> Reply:
        problem = validate_conversation(req)
        if problem is not None:
            obs.invalid_requests.append(problem)
            return Reply.text("400: invalid request")  # what the real API would refuse
        rounds = sum(1 for m in req.messages if m.role == "assistant" and m.tool_calls)
        if rounds >= 3 or (rounds > 0 and not req.choose("another_round", 2)):
            return Reply.text("All done.")
        count = 1 + req.choose("parallel_calls", 3)
        calls = [
            (tool_names[req.choose("which_tool", len(tool_names))], {"n": i}) for i in range(count)
        ]
        return Reply.tools(*calls)

    return policy


def make_tools(sim: Sim, obs: Observed, timeout: float | None, behavior: str) -> list[Any]:
    async def charge(ctx: ToolContext[Any], n: int) -> str:
        """Charge a card (slow, side effect at the end)."""
        await asyncio.sleep(sim.choices.latency("tool.charge.latency", TOOL_LATENCY))
        obs.effect(sim, ctx.tool_call_id, "charge")
        return f"charged {n}"

    def lookup(ctx: ToolContext[Any], n: int) -> str:
        """Look something up (synchronous, side effect immediately)."""
        obs.effect(sim, ctx.tool_call_id, "lookup")
        return f"found {n}"

    async def flaky(ctx: ToolContext[Any], n: int) -> str:
        """Call a service that sometimes fails after doing its work."""
        await asyncio.sleep(sim.choices.latency("tool.flaky.latency", TOOL_LATENCY))
        obs.effect(sim, ctx.tool_call_id, "flaky")
        if sim.choices.chance("tool.flaky.fails", 0.3):
            raise RuntimeError("downstream failed after applying the change")
        return f"flaky ok {n}"

    kwargs: dict[str, Any] = {}
    if timeout is not None:
        kwargs = {"timeout": timeout, "timeout_behavior": behavior}
    # Timeouts are only supported on async tools (the SDK raises otherwise).
    return [function_tool(charge, **kwargs), function_tool(lookup), function_tool(flaky, **kwargs)]


async def main(sim: Sim) -> str:
    obs = Observed()
    sim.loop.set_exception_handler(
        lambda _loop, ctx: obs.loop_errors.append(str(ctx.get("message")))
    )
    sim.invariant(
        Check(
            "tool_side_effect_at_most_once",
            lambda: _assert(
                all(n <= 1 for n in obs.effects.values()),
                f"tool calls executed more than once: "
                f"{ {k: v for k, v in obs.effects.items() if v > 1} }",
            ),
        )
    )
    sim.invariant(
        Check(
            "no_tool_effect_after_run_ended",
            lambda: _assert(
                not obs.late_effects, f"tool side effects after the run ended: {obs.late_effects}"
            ),
        )
    )
    sim.invariant(
        Check(
            "model_requests_are_valid",
            lambda: _assert(
                not obs.invalid_requests,
                f"invalid request sent to the model: {obs.invalid_requests[:1]}",
            ),
        )
    )

    choose = sim.choices.choose
    timeout = [None, 0.5, 1.5][choose("scenario.tool_timeout", 3)]
    behavior = ["error_as_result", "raise_exception"][choose("scenario.timeout_behavior", 2)]
    concurrency = [None, 1, 2][choose("scenario.tool_concurrency", 3)]
    use_guardrail = sim.choices.chance("scenario.guardrail", 0.5)
    guardrail_parallel = not choose("scenario.guardrail_blocking", 2)
    streamed = sim.choices.chance("scenario.streamed", 0.4)
    cancel_mode = ["none", "immediate", "after_turn"][choose("scenario.stream_cancel", 3)]

    tools = make_tools(sim, obs, timeout, behavior)
    sim.http.route(
        "api.openai.com",
        ScriptedModel(make_policy(obs, [t.name for t in tools]), latency=MODEL_LATENCY),
    )

    @input_guardrail(run_in_parallel=guardrail_parallel)
    async def screen(
        ctx: RunContextWrapper[Any], agent: Agent[Any], text: Any
    ) -> GuardrailFunctionOutput:
        await asyncio.sleep(sim.choices.latency("guardrail.latency", MODEL_LATENCY))
        trip = sim.choices.chance("guardrail.trips", 0.4)
        return GuardrailFunctionOutput(output_info=None, tripwire_triggered=trip)

    agent = Agent(
        name="billing",
        instructions="Help the customer.",
        tools=tools,
        model=OpenAIChatCompletionsModel(
            model="gpt-sim", openai_client=openai.AsyncOpenAI(api_key="sim")
        ),
        model_settings=ModelSettings(),
        input_guardrails=[screen] if use_guardrail else [],
    )
    run_config = RunConfig(
        tool_execution=ToolExecutionConfig(max_function_tool_concurrency=concurrency)
    )
    try:
        if not streamed:
            result = await Runner.run(
                agent, "Please sort out my bill.", run_config=run_config, max_turns=8
            )
            obs.outcome = f"ok: {result.final_output}"
        else:
            streaming = Runner.run_streamed(
                agent, "Please sort out my bill.", run_config=run_config, max_turns=8
            )

            async def consume() -> None:
                async for _event in streaming.stream_events():
                    pass

            consumer = asyncio.create_task(consume())
            if cancel_mode != "none":
                await asyncio.sleep(sim.choices.latency("stream.cancel_after", MODEL_LATENCY))
                streaming.cancel(mode=cancel_mode)  # type: ignore[arg-type]
            await consumer
            obs.outcome = f"streamed ({cancel_mode}): {streaming.final_output!r}"
    except EXPECTED_ERRORS as exc:
        obs.outcome = f"raised {type(exc).__name__}"
    finally:
        obs.run_ended_at = sim.now
    # Give orphaned tool tasks (if any) time to finish: they must not.
    await asyncio.sleep(10)
    _assert(not obs.loop_errors, f"unhandled errors in the event loop: {obs.loop_errors[:2]}")
    return obs.outcome


def _assert(ok: bool, message: str) -> None:
    assert ok, message
