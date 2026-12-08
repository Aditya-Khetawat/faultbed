"""faultbed harness for pydantic/pydantic-ai (tested: pydantic-ai-slim 2.79.0).

The agent runs unmodified on its OpenAI model class; only the model is faked (a
ScriptedModel on api.openai.com) and model HTTP calls get faults. Scenario choices:
parallel tool calls, a tool that asks the model to retry (ModelRetry), the agent's retry
budget, UsageLimits (tool_calls_limit, request_limit), and leaving an ``agent.iter()``
run early (which abandons it mid-flight).

Invariants:
  1. each tool call the model issued executes its side effect at most once;
  2. no tool side effect happens after the run returned, raised or was left;
  3. every request to the model is a valid conversation (each tool call answered once);
  4. successful tool calls never exceed ``tool_calls_limit`` (documented: the limit counts
     successful calls and is enforced batch-atomically before a parallel batch runs);
  5. no task exception goes unretrieved.
"""

from __future__ import annotations

import asyncio
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")

import openai
from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.exceptions import AgentRunError
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.usage import UsageLimits

from faultbed import Check, LatencyDist, Sim, SimConfig
from faultbed.faults import Faults, HttpFaults
from faultbed.llm import ModelRequest, Reply, ScriptedModel

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hunt_common import validate_conversation

TOOL_LATENCY = LatencyDist.uniform(0.0, 3.0, steps=13)
MODEL_LATENCY = LatencyDist.uniform(0.1, 2.0, steps=20)
CONFIG = SimConfig(faults=Faults(http=HttpFaults(error_5xx=0.08, response_lost=0.05)))
EXPECTED: tuple[type[BaseException], ...] = (AgentRunError, openai.APIError)


@dataclass
class Observed:
    effects: dict[str, int] = field(default_factory=dict)
    successes: int = 0
    late: list[str] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)
    loop_errors: list[str] = field(default_factory=list)
    ended_at: float | None = None

    def effect(self, sim: Sim, call_id: str, tool: str) -> None:
        self.effects[call_id] = self.effects.get(call_id, 0) + 1
        sim.effect(f"tool:{tool}:{call_id}")
        if self.ended_at is not None:
            self.late.append(f"{tool} {call_id} at t={sim.now:.3f}")


async def main(sim: Sim) -> str:
    obs = Observed()
    sim.loop.set_exception_handler(lambda _l, ctx: obs.loop_errors.append(str(ctx.get("message"))))
    choose = sim.choices.choose
    limit = [None, 1, 2, 3, 5][choose("scenario.tool_calls_limit", 5)]
    request_limit = [None, 2, 4][choose("scenario.request_limit", 3)]
    retries = [0, 1, 2][choose("scenario.retries", 3)]
    leave_early = sim.choices.chance("scenario.leave_iter_early", 0.3)

    sim.invariant(
        Check(
            "tool_side_effect_at_most_once",
            lambda: _check(
                all(n <= 1 for n in obs.effects.values()),
                f"tool calls executed more than once: { {k: v for k, v in obs.effects.items() if v > 1} }",
            ),
        )
    )
    sim.invariant(
        Check(
            "no_tool_effect_after_run_ended",
            lambda: _check(not obs.late, f"tool side effects after the run ended: {obs.late}"),
        )
    )
    sim.invariant(
        Check(
            "model_requests_are_valid",
            lambda: _check(
                not obs.invalid, f"invalid request sent to the model: {obs.invalid[:1]}"
            ),
        )
    )
    sim.invariant(
        Check(
            "tool_calls_limit_respected",
            lambda: _check(
                limit is None or obs.successes <= limit,
                f"{obs.successes} successful tool calls with tool_calls_limit={limit}",
            ),
        )
    )

    names = ["charge", "lookup", "picky"]

    def policy(req: ModelRequest) -> Reply:
        problem = validate_conversation(req)
        if problem is not None:
            obs.invalid.append(problem)
            return Reply.text("400: invalid request")
        rounds = sum(1 for m in req.messages if m.role == "assistant" and m.tool_calls)
        if rounds >= 3 or (rounds > 0 and not req.choose("another_round", 2)):
            return Reply.text("All done.")
        count = 1 + req.choose("parallel_calls", 3)
        return Reply.tools(*[(names[req.choose("which_tool", 3)], {"n": i}) for i in range(count)])

    sim.http.route("api.openai.com", ScriptedModel(policy, latency=MODEL_LATENCY))
    agent = Agent(
        OpenAIChatModel("gpt-sim", provider=OpenAIProvider(api_key="sim")),
        retries=retries,
        instructions="Help the customer.",
    )

    @agent.tool
    async def charge(ctx: RunContext[None], n: int) -> str:
        """Charge a card (slow; the side effect lands at the end)."""
        await asyncio.sleep(sim.choices.latency("tool.charge.latency", TOOL_LATENCY))
        obs.effect(sim, ctx.tool_call_id or "?", "charge")
        obs.successes += 1
        return f"charged {n}"

    @agent.tool
    def lookup(ctx: RunContext[None], n: int) -> str:
        """Look something up (synchronous)."""
        obs.effect(sim, ctx.tool_call_id or "?", "lookup")
        obs.successes += 1
        return f"found {n}"

    @agent.tool
    async def picky(ctx: RunContext[None], n: int) -> str:
        """Validate input; asks the model to retry sometimes (no side effect then)."""
        await asyncio.sleep(sim.choices.latency("tool.picky.latency", TOOL_LATENCY))
        if sim.choices.chance("tool.picky.retry", 0.4):
            raise ModelRetry("n looks wrong, try again")
        obs.effect(sim, ctx.tool_call_id or "?", "picky")
        obs.successes += 1
        return f"accepted {n}"

    limits = UsageLimits(tool_calls_limit=limit, request_limit=request_limit)
    outcome = ""
    try:
        if leave_early:
            async with agent.iter("Please sort out my bill.", usage_limits=limits) as run:
                stop_after = 1 + choose("iter.stop_after_nodes", 4)
                seen = 0
                async for _node in run:
                    seen += 1
                    if seen >= stop_after:
                        break
            outcome = f"left early after {seen} nodes"
        else:
            result = await agent.run("Please sort out my bill.", usage_limits=limits)
            outcome = f"ok: {result.output}"
    except EXPECTED as exc:
        outcome = f"raised {type(exc).__name__}"
    finally:
        obs.ended_at = sim.now
    await asyncio.sleep(10)  # orphaned tool work, if any, would land now
    _check(not obs.loop_errors, f"unhandled errors in the event loop: {obs.loop_errors[:2]}")
    return outcome


def _check(ok: bool, message: str) -> None:
    assert ok, message
