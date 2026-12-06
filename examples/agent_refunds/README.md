# Example: a refund agent, replayed offline and explored with faults

`agent.py` is a plain OpenAI-SDK tool loop (no faultbed imports). It works through support tickets, calls a `send_refund` tool, and checkpoints its conversation after every model turn and tool result, so a restarted process resumes where it stopped. The refund is idempotent: its key is the model's tool-call id, which is in the checkpoint.

| File | What it is |
|---|---|
| `agent.py` | the agent: unmodified SDK code with an injected store and refund function |
| `policy.py` | a `ScriptedModel` policy (refund the order named in the ticket once, then confirm) and the tickets |
| `record.py` | records the agent's model calls into a cassette, offline (from the policy) or `--live` against any OpenAI-compatible endpoint, such as a local Ollama model |
| `cassettes/refunds.json` | the committed cassette (4 model calls; only `content-type` headers kept) |
| `scenario.py` | `replay_main` replays the cassette in strict mode; `explore_main` swaps in the `ScriptedModel` and lets the agent crash at any I/O |

What the tests check (`tests/examples/test_agent_refunds.py`, no API key, no network):

- the cassette replays offline in strict mode, with no misses and the same answers as when recorded;
- **100 replays give one identical trace hash**;
- a Hypothesis search of `explore_main` (crashes right after the refund API applies a refund, and before checkpoint writes) finds no double refund.

Planted bug 8 (`examples/planted_bugs/agent_tool_reexecuted_on_resume`) is the same agent without the idempotency key: faultbed finds the double refund in a few runs and shrinks it to one decision, *the process crashed right after the refund took effect*.

To re-record (offline):

```
uv run python examples/agent_refunds/record.py
```
