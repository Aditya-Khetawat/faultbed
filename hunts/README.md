# Hunting harnesses (M5)

One folder per target repository. A harness runs the library's real code inside a faultbed simulation (only the model or the external broker is faked), states the library's guarantees as invariants, and searches for schedules that break them. Each finding is then reproduced with plain asyncio, outside faultbed, before it counts. See `bug-reports/LOG.md` for outcomes.

The libraries are not dependencies of faultbed. Install a target into a separate environment, then run its harness with the campaign runner (a seed sweep plus Hypothesis searches):

```
uv venv .venv-hunt && uv pip install --python .venv-hunt -e . taskiq==0.13.0
.venv-hunt/Scripts/python hunts/run_campaign.py hunts/taskiq/tq_harness.py --seeds 3000 --searches 3 --examples 800
```

Results go to `<folder>/results/<harness>-campaign.json`, with any failing artifact beside it. Replay one with `faultbed replay ARTIFACT --target hunts/taskiq/tq_harness.py:main`.

| Folder | Library (version tested) | Harness |
|---|---|---|
| `openai_agents/` | openai-agents 0.26.2 | `oa_harness.py` (own `campaign.py`) |
| `langgraph/` | langgraph 1.2.25 | `lg_fanout.py`, `lg_agent.py` (own `campaign.py`) |
| `pydantic_ai/` | pydantic-ai-slim[openai] 2.79.0 | `pai_harness.py` |
| `procrastinate/` | procrastinate 3.12.0 | `pc_harness.py` |
| `taskiq/` | taskiq 0.13.0 | `tq_harness.py` |
| `faststream/` | faststream[redis] `main` at 8fc6ae1 (0.7.9 has a known, fixed bug) | `fs_harness.py` |

Harnesses whose library has a drafted bug take `FAULTBED_PATCH_KNOWN=1`. That applies the fix suggested in the draft, so a campaign can look for other bugs without the known one masking them.
