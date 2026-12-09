# ADR-0007: The LLM and tool boundary: routed SDKs, cassettes, a scripted model, tool effects

- **Status:** Accepted
- **Date:** 2026-12-06

## Context

This makes agent workflows testable offline ([design goals](../design-goals.md#llm)): record and replay model calls, explore agent paths that were never recorded, and track tool side effects. Probing the current SDKs showed:

- `openai` 3.65 and `anthropic` 2.17 accept `http_client=`, but by default they build their own clients on **`httpx2`**, Pydantic's fork of httpx with the same API, not on `httpx`. faultbed's router (ADR-0005) patched only `httpx`, so an unmodified SDK call reached the real-network guard (a `getaddrinfo` in httpcore2). It failed loudly, as intended, but was unusable.
- Once routed, both SDKs run unmodified and deterministically inside a simulation: retries, platform headers and pydantic parsing included.

## Decision

- **The router patches every httpx-family default transport** that is installed (`httpx`, `httpx2`). It converts `httpx2` requests and responses at the boundary, so routes and handlers keep plain `httpx` types. The recording context manager does the same. **No SDK code changes and no custom `http_client`** are needed: `sim.http.route("api.openai.com", target)` is enough.
- **Cassettes** (`faultbed.llm.Cassette`) are route targets. Requests match on method + URL + canonical JSON body (sorted keys, configurable volatile fields removed) + occurrence index. Responses are served after their recorded latency in virtual time. Only `content-type` is kept from response headers, so request ids, dates and cookies never reach the file. Modes:
  - `strict`: a miss fails the run with a `config` failure.
  - `replay`: a miss goes to a `fallback` handler, typically a `ScriptedModel`, so faults can take an agent off the recorded path and keep running.
  - `record`: outside a simulation only, through `faultbed.llm.recording(...)`, which patches the default transports for the duration. It can record from the real network (keeping SSE chunks and their real gaps) or from an `upstream` handler (to build fixture cassettes with no key).
- **`CassetteTransport`** serves a cassette to an `httpx` client you construct yourself, streaming chunks with their recorded gaps (virtual time inside a simulation). Through the router, a streamed response arrives whole after the total recorded latency, because the router reads complete responses.
- **`ScriptedModel`** is a route target that speaks the OpenAI Chat Completions and Anthropic Messages wire formats, non-streaming and SSE. A policy function maps a normalized conversation (`ModelRequest`) to a `Reply` (text and/or tool calls). Tool-call ids are a digest of the conversation so far, so an agent resuming from a checkpoint sees the same ids, which is what an idempotency key derived from them needs. `req.choose(kind, n)` lets a policy express model nondeterminism as simulated choices. Outside a simulation it answers instantly, so it can feed `recording(upstream=...)`.
- **`@faultbed.tool(effect="refund:{order_id}")`** records every call (arguments, result or error, start time, finish time, process) in `sim.tool_calls` and the trace. A successful call records the side effect, so `at_most_once(...)` and `exactly_once(...)` apply to tools directly. Outside a simulation it is a plain function.
- **Minimizer (an addendum to ADR-0006).** Hypothesis's shrinker improves a choice sequence a few choices at a time, which stalled on long runs (250 → 170 decisions after 44 s on `lock_leak_on_cancel`). Hypothesis's shrink now gets a time budget (default 10 s after the first failure). It is followed by faultbed's own minimizer, which addresses decisions by `(kind, occurrence)` so they stay pinned to their operation when other changes reorder the program. It tries each decision alone, then removes groups of decisions (ddmin), then lowers each value, all within a run budget. The result is still verified by strict replay before it is saved.

## Alternatives considered

- **Require `http_client=httpx.AsyncClient(transport=...)` in agent code.** That is not "unmodified", and it misses clients created inside libraries. Rejected.
- **Patching SDK methods (`chat.completions.create`).** That is coupled to SDK versions and skips the SDKs' own retry and parsing behaviour, which faults should exercise. Rejected.
- **Matching cassettes on the full request including headers.** Headers carry SDK versions, retry counts and request ids, so every SDK upgrade would invalidate cassettes. Rejected.

## Consequences

- An HTTP library outside the httpx family (aiohttp, requests) is not routed. Inside a simulation it hits the socket guard and fails loudly. The Anthropic SDK's optional aiohttp backend falls in this group.
- A cassette pins the recorded path. Exploring with faults needs `ScriptedModel` (directly, or as the `replay` fallback). The trade-off: cassettes give fidelity, scripted models give exploration.
- Model output is only as realistic as the policy. faultbed tests the agent's *handling* of model behaviour (tool calls, retries, crashes, resumption), not model quality.
