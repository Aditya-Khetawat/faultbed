"""faultbed harness: a LangGraph ReAct agent with parallel tool calls, crashed and resumed.

``create_react_agent`` (langgraph.prebuilt) with a durable InMemorySaver, driven by a
ScriptedModel on api.openai.com that asks for 1-3 tool calls per turn (in parallel). The
process running the agent may be killed (kill -9) at a chosen moment; it restarts and
resumes the thread from the checkpointer.

Re-running tools after a crash is documented LangGraph behaviour (make tools idempotent),
so tool re-execution is not checked. What must hold:
  1. every request the model receives is a valid conversation (each tool call answered by
     exactly one tool result; the real API rejects anything else);
  2. the final state's messages are a valid conversation too;
  3. the agent reaches a final answer (liveness).
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.prebuilt import create_react_agent

from faultbed import Check, LatencyDist, Sim, SimConfig
from faultbed.llm import ModelRequest, Reply, ScriptedModel

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hunt_common import validate_conversation

TOOL_LATENCY = LatencyDist.uniform(0.0, 2.0, steps=9)
CONFIG = SimConfig()


def final_conversation_problem(messages: list[Any]) -> str | None:
    pending: list[str] = []
    for m in messages:
        if isinstance(m, AIMessage):
            if pending:
                return f"AI turn while tool calls {pending} have no result"
            pending = [c["id"] for c in m.tool_calls]
        elif isinstance(m, ToolMessage):
            if m.tool_call_id not in pending:
                return f"tool result for a call that is not pending: {m.tool_call_id}"
            pending.remove(m.tool_call_id)
    return f"final state has unanswered tool calls {pending}" if pending else None


async def main(sim: Sim) -> str:
    invalid: list[str] = []
    state: dict[str, Any] = {"final": None, "attempt": 0}

    def policy(req: ModelRequest) -> Reply:
        problem = validate_conversation(req)
        if problem is not None:
            invalid.append(problem)
            return Reply.text("400: invalid request")
        rounds = sum(1 for m in req.messages if m.role == "assistant" and m.tool_calls)
        if rounds >= 2 or (rounds > 0 and not req.choose("another_round", 2)):
            return Reply.text("All done.")
        count = 1 + req.choose("parallel_calls", 3)
        return Reply.tools(*[("work", {"n": rounds * 10 + i}) for i in range(count)])

    sim.http.route("api.openai.com", ScriptedModel(policy, latency=TOOL_LATENCY))
    sim.invariant(
        Check(
            "model_requests_are_valid",
            lambda: _check(not invalid, f"invalid request sent to the model: {invalid[:1]}"),
        )
    )

    @tool
    async def work(n: int) -> str:
        """Do some work."""
        await asyncio.sleep(sim.choices.latency("tool.work", TOOL_LATENCY))
        sim.effect(f"work:{n}")
        return f"worked {n}"

    saver = InMemorySaver()  # durable: outlives the agent process
    config = {"configurable": {"thread_id": "t1"}}
    durability = ["sync", "async", "exit"][sim.choices.choose("scenario.durability", 3)]

    async def runner() -> None:
        agent = create_react_agent(
            ChatOpenAI(model="gpt-sim", api_key="sim"), [work], checkpointer=saver
        )
        state["attempt"] += 1
        snapshot = await agent.aget_state(config)
        payload = None if snapshot.values else {"messages": [("user", "Do the work.")]}
        result = await agent.ainvoke(payload, config, durability=durability)
        state["final"] = result["messages"]

    proc = sim.process("agent", runner, restart_delay=LatencyDist.fixed(1.0))
    if sim.choices.chance("scenario.crash", 0.7):
        await asyncio.sleep(sim.choices.latency("crash.at", LatencyDist.uniform(0, 6, 25)))
        proc.crash(mode="kill")
    await sim.wait_until(lambda: state["final"] is not None, timeout=120, name="agent_finishes")
    problem = final_conversation_problem(state["final"])
    _check(problem is None, f"final conversation invalid (durability={durability}): {problem}")
    return f"{durability}: attempts={state['attempt']} messages={len(state['final'])}"


def _check(ok: bool, message: str) -> None:
    assert ok, message
