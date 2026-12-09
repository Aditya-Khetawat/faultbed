# Prior-art survey

Surveyed on 2026-12-05. For each tool I read the README or PyPI description and its repository metadata. **I have not run any of these tools.** The claims below are what their own documentation says.

faultbed's [goals](design-goals.md), used as columns:

1. Runs unmodified async Python services and agents.
2. Application-level fault models for webhooks and queues: duplicates, reordering, at-least-once redelivery, "effect applied but response lost".
3. Record and replay at the LLM and tool boundary.
4. Shrinking through Hypothesis.
5. Evidence: bugs in real open-source code that maintainers have confirmed.

## Comparison

| Tool | Kind | 1 | 2 | 3 | 4 | 5 | Notes |
|---|---|---|---|---|---|---|---|
| [Usman-Siddiqi/SimLoop](https://github.com/Usman-Siddiqi/SimLoop) | Python asyncio DST, alpha, created 2026-11, 0 stars, not on PyPI | Yes | Partial: TCP/UDP faults and simulated Redis/PG/MySQL/NATS servers; no webhook or queue semantics | No | Own choice-sequence shrinker, "like Hypothesis" | 45 bugs it calls confirmed in libraries (aiojobs, cashews, coredis, ...); by its own account **none reported upstream yet** | Default scheduler **reorders ready callbacks**; offers `fifo` and re-checks each finding under FIFO. The strongest competitor on goal 1 and on evidence. |
| [VideoGameOutlaw/seedwright](https://github.com/VideoGameOutlaw/seedwright) | Python asyncio DST, created 2026-12-01, AI-built experiment, 0 stars, not on PyPI | Yes | Partial: TCP/UDP, disk, power-loss faults | No | Own 1-minimal shrinker | No: planted bugs only, and says so | Random, PCT, coverage-guided and DPOR search; linearizability, Elle-style and LTL oracles. The default `granularity=task` can produce orders a real loop can't. |
| [dhruvl/simloop](https://github.com/dhruvl/simloop) (PyPI `simloop` 0.2.2) | Python asyncio DST with a pytest plugin, `@sim_test(seeds=N)` | Yes | Partial: network latency, loss, crashes | No | No; Hypothesis can be stacked on top for *inputs* only | No | Its API is close to the brief's `@sim_test` |
| [raunaksahahere/detloop](https://github.com/raunaksahahere/detloop) (PyPI 0.1.0) | Python asyncio DST for services | Yes | Partial: network, partitions, crash/restart | No | Own | No | Has linearizability checks |
| [klimavojtech2002/seedloop](https://github.com/klimavojtech2002/seedloop) (PyPI 0.4.1) | Python asyncio DST | Pure async *logic* only, by its own statement | Network faults, partitions | No | No | No | 3 stars |
| [mandipadk/simloom](https://github.com/mandipadk/simloom), [louistarwars/Detangle](https://github.com/louistarwars/Detangle) | Python asyncio DST | Yes | Schedules and faults | No | ? | No | Barely described; 1 star each |
| [rouviere-german/deterministic-agent-simulator](https://github.com/rouviere-german/deterministic-agent-simulator) | A DST harness for **one** support-desk agent | No: the agent is written against the harness's ports (clock, llm, tools, store) | Yes, inside its fake world: duplicates, timeout after commit, crashes | Partial: a seeded `SimLLM` policy plus a live Anthropic adapter; no cassettes | Own delta-debugging | No | The closest match to faultbed's agent story, but an application rather than a reusable library |
| [Antithesis](https://antithesis.com) | Commercial deterministic hypervisor | Yes, any language in containers | Through the SDK and its fault injector | No | Own | Yes, but closed and paid | The gold standard; not an option for an OSS library |
| Go: [hmdsefi/faultline](https://github.com/hmdsefi/faultline), [kunalgoesbyken/seedfall](https://github.com/kunalgoesbyken/seedfall), [prince776/go-dst-kit](https://github.com/prince776/go-dst-kit), gosim | Go DST | Not Python | Network and crash faults | No | No | ? | 0–11 stars |
| SimNode (`simnodejs`) | Node.js DST | Not Python | HTTP proxy, virtual time | No | No | ? | Unverified |
| Rust: madsim, turmoil, shuttle | Rust DST | Not Python | Network | No | No | Used in real projects | Background only |
| Hypothesis stateful testing | Property-based state machines | No control over time or scheduling | No | No | Yes | Yes, widely | The shrinking engine we intend to *use* |
| VCR.py / pytest-recording; LLM cassette libraries (llmvcr, evalcraft, llmtivo, standin, ...) | HTTP and LLM record/replay | n/a | No | Yes | No | n/a | Cassettes alone do no schedule or fault exploration |
| Temporal (Python SDK replayer, time-skipping test env); DBOS | Durable-execution engines | Only workflows written for that engine | Their own retry semantics | No | No | n/a | Replay checks workflow determinism; it doesn't explore faults in arbitrary code |
| HookChaos, Carbon Layer | Webhook chaos CLIs (real HTTP) | Yes, black-box | Duplicates and reordering | No | No | ? | Not deterministic, no replay or shrinking |

## Conclusion

**No surveyed tool does goals 1–4 together.** Goal 1 on its own (an asyncio loop with virtual time, seeded faults, seed replay and a pytest plugin) is now crowded: at least seven Python libraries have appeared since mid-2026, all alpha and with 0–3 stars, several of them AI-built. faultbed cannot claim novelty for that part.

These still appear open:

- **Application-level infrastructure models.** A multi-worker ASGI app, at-least-once webhooks with "fetch current object", queues with visibility timeouts, and a SQL DB with a yield point per statement plus "commit lost after apply". Existing tools model TCP/UDP and disks, not webhook or queue semantics.
- **The LLM and tool boundary integrated with DST.** Cassettes plus `ScriptedModel` plus `@sim.tool` effect tracking, under the same choice source and replay artifact.
- **Hypothesis as the choice source,** so the shrinker and example database are shared with the user's existing property tests.
- **FIFO-only scheduling by construction (ADR-0001).** SimLoop and seedwright reorder ready callbacks by default and then re-check findings or document the risk. faultbed's results are always explainable as I/O timing.
- **Maintainer-confirmed bugs in application-level code** (webhook handlers, billing, job workers). SimLoop's 45 library bugs set a high bar on volume, but by its own account none has been confirmed upstream yet.
