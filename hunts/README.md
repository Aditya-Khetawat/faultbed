# Hunting harnesses (M5)

One folder per target repository. A harness runs the library's real code inside a faultbed simulation (only the model or the external broker is faked), states the library's guarantees as invariants, and searches for schedules that break them. Each finding is then reproduced with plain asyncio, outside faultbed, before it counts. See `bug-reports/LOG.md` for outcomes.

The libraries are not dependencies of faultbed. Install a target into a separate environment to run its harness, for example:

```
uv venv .venv-hunt && uv pip install --python .venv-hunt -e . openai-agents==0.26.2
.venv-hunt/Scripts/python -m pytest hunts/openai_agents
```
