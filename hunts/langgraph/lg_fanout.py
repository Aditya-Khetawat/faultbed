"""faultbed harness for langchain-ai/langgraph (tested: 1.2.25).

A fan-out graph: START -> {a, b, c} -> join -> END. The branches run in parallel in one
superstep and append their name to a reducer list (operator.add). Branch work takes a
simulated time and records a side effect when it completes. The checkpointer
(InMemorySaver) is durable: it is created outside the process that runs the graph.

Two failure modes, chosen per run:
  * "raise": branch b raises on its first attempt (a transient error); the caller then
    resumes the thread with ainvoke(None, config).
  * "crash": the process running the graph is killed (kill -9) at a chosen moment and
    restarts after a delay, then resumes the thread from the checkpointer.

Durability mode ("sync", "async", "exit") is a choice too.

Invariants:
  1. the final state's list holds each branch exactly once (no duplicated or lost writes);
  2. in "raise" mode with durability "sync" or "async": a branch that completed
     successfully before the failure is not executed again on resume (LangGraph's
     documented pending-writes guarantee);
  3. the graph reaches END (liveness).
"""

from __future__ import annotations

import asyncio
import operator
from typing import Annotated, Any, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from faultbed import Check, LatencyDist, Sim, SimConfig

WORK = LatencyDist.uniform(0.0, 2.0, steps=9)  # 0.25 s steps: equal completion times occur
CONFIG = SimConfig()
BRANCHES = ("a", "b", "c")


class State(TypedDict):
    done: Annotated[list[str], operator.add]
    joined: bool


def build(sim: Sim, log: dict[str, Any]) -> Any:
    def branch(name: str) -> Any:
        async def run(state: State) -> dict[str, Any]:
            log["starts"].append((name, log["attempt"]))
            await asyncio.sleep(sim.choices.latency(f"branch.{name}.work", WORK))
            if name == "b" and log["mode"] == "raise" and log["attempt"] == 1:
                raise RuntimeError("transient failure in branch b")
            log["completions"].append((name, log["attempt"], sim.now))
            sim.effect(f"branch:{name}")
            return {"done": [name]}

        run.__name__ = name
        return run

    async def join(state: State) -> dict[str, Any]:
        return {"joined": True}

    g = StateGraph(State)
    for name in BRANCHES:
        g.add_node(name, branch(name))
        g.add_edge(START, name)
        g.add_edge(name, "join")
    g.add_node("join", join)
    g.add_edge("join", END)
    return g


async def main(sim: Sim) -> dict[str, Any]:
    choose = sim.choices.choose
    mode = ["raise", "crash"][choose("scenario.mode", 2)]
    durability = ["sync", "async", "exit"][choose("scenario.durability", 3)]
    saver = InMemorySaver()  # durable: outlives the process that runs the graph
    config = {"configurable": {"thread_id": "t1"}}
    log: dict[str, Any] = {
        "mode": mode,
        "attempt": 0,
        "starts": [],
        "completions": [],
        "final": None,
    }
    graph = build(sim, log).compile(checkpointer=saver)

    def final_has_each_branch_once() -> None:
        final = log["final"]
        if final is None:
            return
        assert sorted(final["done"]) == sorted(BRANCHES), (
            f"final state lists {final['done']} (durability={durability}, mode={mode})"
        )

    sim.invariant(Check("final_state_has_each_branch_once", final_has_each_branch_once))

    async def runner() -> None:
        while log["final"] is None:
            log["attempt"] += 1
            # Resume from the checkpoint if there is one; with durability="exit" a crash
            # leaves none (documented), so a correct caller starts the run again.
            has_checkpoint = await saver.aget_tuple(config) is not None  # type: ignore[arg-type]
            payload = None if has_checkpoint else {"done": [], "joined": False}
            try:
                log["final"] = await graph.ainvoke(payload, config, durability=durability)
            except RuntimeError:
                pass  # transient: resume the thread

    proc = sim.process("graph-worker", runner, restart_delay=LatencyDist.fixed(1.0))
    if mode == "crash":
        await asyncio.sleep(sim.choices.latency("crash.at", WORK))
        proc.crash(mode="kill")
    await sim.wait_until(lambda: log["final"] is not None, timeout=120, name="graph_reaches_end")

    if mode == "raise" and durability in ("sync", "async"):
        first_attempt_done = {n for n, attempt, _ in log["completions"] if attempt == 1}
        rerun = sorted(n for n, attempt in log["starts"] if attempt > 1 and n in first_attempt_done)
        assert not rerun, (
            f"branches {rerun} completed successfully in the failed attempt but ran again "
            f"on resume (durability={durability}); completions={log['completions']}"
        )
    return {
        "mode": mode,
        "durability": durability,
        "final": log["final"]["done"],
        "attempts": log["attempt"],
    }
