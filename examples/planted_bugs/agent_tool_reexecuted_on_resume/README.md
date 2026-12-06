# An agent re-executes a tool when it resumes

**The bug.** A support agent (a plain OpenAI-SDK tool loop) checkpoints its conversation to durable storage after every model turn and every tool result, so it can resume after a crash. The tool call and its checkpoint are not atomic. If the process dies after the refund API has applied a refund but before the tool result is checkpointed, the resumed agent finds the assistant's tool call with no result and executes it again: a second refund.

**Scenario** (`scenario.py`). The model is a `ScriptedModel` (no API key, no network): it reads the order from the ticket, calls `send_refund` once, then confirms. The agent process may crash right after an HTTP call took effect (`http.crash_after_effect`) or before a checkpoint write. It restarts and resumes from its checkpoint.

**Invariant.** `at_most_once("refund:o-N")` for every order, checked after every step. Liveness: every ticket is eventually done.

**The fix** (`fixed.py`). The tool call and the checkpoint still cannot be made atomic, so the tool is made idempotent: the refund carries an `Idempotency-Key` equal to the model's tool-call id, which is stored in the checkpoint. A re-executed call returns the original refund.

Run it:

```
uv run pytest tests/planted -k agent_tool_reexecuted_on_resume
```
