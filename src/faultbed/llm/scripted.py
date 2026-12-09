"""ScriptedModel: a deterministic fake LLM API for exploring agent workflows offline.

Cassettes give fidelity on the recorded path. Once faults change an agent's path, its
requests stop matching the recording. A ScriptedModel answers *any* request from a plain
function, so agent workflows can be explored with no API calls::

    def policy(req: ModelRequest) -> Reply:
        if not req.called("lookup_order"):
            return Reply.tool("lookup_order", order_id="o-1")
        return Reply.text("Refund issued.")

    sim.http.route("api.openai.com", ScriptedModel(policy))      # OpenAI SDK, unmodified
    sim.http.route("api.anthropic.com", ScriptedModel(policy))   # Anthropic SDK, unmodified

It speaks the OpenAI Chat Completions API (``POST .../chat/completions``) and the Anthropic
Messages API (``POST .../messages``), streaming (SSE) and not. Tool-call ids are derived
from the conversation so far, so an agent that resumes from a checkpoint sees the same ids
again. The policy may make simulated choices with ``req.choose(kind, n)`` (a model that
sometimes calls a tool twice, for example). Responses arrive after a chosen latency.
"""

from __future__ import annotations

import hashlib
import json
import weakref
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from faultbed.core.choices import LatencyDist

Api = Literal["openai", "anthropic"]
DEFAULT_LATENCY = LatencyDist.uniform(0.2, 3.0, steps=29)


@dataclass
class ToolCall:
    """A tool call the model asked for in one conversation turn."""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class Message:
    """One normalised conversation turn (both APIs map onto this)."""

    role: str  # "system", "user", "assistant" or "tool"
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    #: For role "tool": the id of the call this result answers.
    tool_call_id: str | None = None


@dataclass
class ModelRequest:
    """One model call as a ``ScriptedModel`` policy sees it, for either API."""

    api: Api
    model: str
    messages: list[Message]
    tools: list[str]
    raw: dict[str, Any]
    _name: str = "model"

    @property
    def last(self) -> Message:
        return self.messages[-1]

    def calls(self, name: str | None = None) -> list[ToolCall]:
        """Tool calls the assistant has made so far (optionally only ``name``)."""
        return [c for m in self.messages for c in m.tool_calls if name is None or c.name == name]

    def called(self, name: str) -> bool:
        return bool(self.calls(name))

    def results(self) -> dict[str, str]:
        """Tool results so far, by tool-call id."""
        return {
            m.tool_call_id: m.text for m in self.messages if m.role == "tool" and m.tool_call_id
        }

    def result_of(self, name: str) -> str | None:
        """The text of the latest result of tool ``name``, if any."""
        results = self.results()
        for call in reversed(self.calls(name)):
            if call.id in results:
                return results[call.id]
        return None

    def user_text(self) -> str:
        return "\n".join(m.text for m in self.messages if m.role == "user")

    def choose(self, kind: str, n: int) -> int:
        """A simulated choice (index 0 = the model's usual behaviour; always 0 outside a
        simulation, for example while recording a fixture cassette)."""
        from faultbed import sim as sim_module

        sim = sim_module._current
        return 0 if sim is None else sim.choices.choose(f"model.{self._name}.{kind}", n)


@dataclass
class Reply:
    """What a ``ScriptedModel`` policy answers: text, tool calls, or both."""

    text: str = ""
    tool_calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    @classmethod
    def say(cls, text: str) -> Reply:
        return cls(text=text)

    @classmethod
    def tool(cls, name: str, /, **arguments: Any) -> Reply:
        return cls(tool_calls=[(name, arguments)])

    @classmethod
    def tools(cls, *calls: tuple[str, dict[str, Any]], text: str = "") -> Reply:
        return cls(text=text, tool_calls=list(calls))


# ``Reply.text(...)`` reads best in policies; keep ``text`` as the field too.
Reply.text = classmethod(lambda cls, text: cls(text=text))  # type: ignore[assignment]


Policy = Callable[[ModelRequest], Reply]


def _text_of(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            p.get("text", "") if isinstance(p, dict) else str(p) for p in content if p is not None
        )
    return str(content)


def _parse_openai(body: dict[str, Any]) -> tuple[list[Message], list[str]]:
    messages: list[Message] = []
    for m in body.get("messages", []):
        calls = [
            ToolCall(
                c.get("id", ""),
                c.get("function", {}).get("name", ""),
                json.loads(c.get("function", {}).get("arguments") or "{}"),
            )
            for c in m.get("tool_calls") or []
        ]
        messages.append(
            Message(
                role=m.get("role", "user"),
                text=_text_of(m.get("content")),
                tool_calls=calls,
                tool_call_id=m.get("tool_call_id"),
            )
        )
    tools = [t.get("function", {}).get("name", t.get("name", "")) for t in body.get("tools", [])]
    return messages, tools


def _parse_anthropic(body: dict[str, Any]) -> tuple[list[Message], list[str]]:
    messages: list[Message] = []
    system = body.get("system")
    if system:
        messages.append(Message("system", _text_of(system)))
    for m in body.get("messages", []):
        content = m.get("content")
        if isinstance(content, str):
            messages.append(Message(m.get("role", "user"), content))
            continue
        text_parts: list[str] = []
        calls: list[ToolCall] = []
        for block in content or []:
            kind = block.get("type")
            if kind == "text":
                text_parts.append(block.get("text", ""))
            elif kind == "tool_use":
                calls.append(ToolCall(block["id"], block["name"], block.get("input") or {}))
            elif kind == "tool_result":
                messages.append(
                    Message(
                        "tool", _text_of(block.get("content")), tool_call_id=block["tool_use_id"]
                    )
                )
        if text_parts or calls:
            messages.append(Message(m.get("role", "user"), "".join(text_parts), tool_calls=calls))
    tools = [t.get("name", "") for t in body.get("tools", [])]
    return messages, tools


def _conversation_digest(messages: list[Message]) -> str:
    doc = [
        [m.role, m.text, [[c.name, c.arguments] for c in m.tool_calls], m.tool_call_id]
        for m in messages
    ]
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()[:12]


class ScriptedModel:
    """A route handler for an LLM API host; see the module docstring."""

    def __init__(
        self, policy: Policy, *, latency: LatencyDist = DEFAULT_LATENCY, name: str = "model"
    ) -> None:
        self.policy = policy
        self.latency = latency
        self.name = name
        #: Every request the model answered in the current run: (api, ModelRequest, Reply).
        self.log: list[tuple[Api, ModelRequest, Reply]] = []
        self._sim: Any = None

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        import asyncio

        from faultbed import sim as sim_module

        path = request.url.path.rstrip("/")
        if request.method != "POST":
            return httpx.Response(405, json={"error": "method not allowed"})
        api: Api
        if path.endswith("/chat/completions"):
            api = "openai"
        elif path.endswith("/messages"):
            api = "anthropic"
        else:
            return httpx.Response(404, json={"error": f"ScriptedModel has no route {path}"})
        body = json.loads(request.content or b"{}")
        messages, tools = (_parse_openai if api == "openai" else _parse_anthropic)(body)
        req = ModelRequest(api, body.get("model", "scripted"), messages, tools, body, self.name)
        sim = sim_module._current  # None outside a simulation (fixture recording)
        if sim is not None:
            if self._sim is None or self._sim() is not sim:
                self.log = []  # a model object is reused by many runs: each starts fresh
                self._sim = weakref.ref(sim)
            await asyncio.sleep(sim.choices.latency(f"model.{self.name}.latency", self.latency))
        reply = self.policy(req)
        self.log.append((api, req, reply))
        if sim is not None:
            sim.loop.record(
                "model.reply",
                model=self.name,
                api=api,
                tools=[name for name, _ in reply.tool_calls],
                text=reply.text[:80],
            )
        digest = _conversation_digest(messages)
        ids = [f"call_{digest}_{i}" for i in range(len(reply.tool_calls))]
        stream = bool(body.get("stream"))
        if api == "openai":
            return _openai_response(req, reply, ids, digest, stream)
        return _anthropic_response(req, reply, ids, digest, stream)


# -- wire formats ----------------------------------------------------------------------------


def _usage_tokens(req: ModelRequest, reply: Reply) -> tuple[int, int]:
    prompt = sum(len(m.text.split()) for m in req.messages) + 1
    completion = len(reply.text.split()) + 5 * len(reply.tool_calls) + 1
    return prompt, completion


def _sse(events: list[tuple[str | None, Any]]) -> httpx.Response:
    lines: list[str] = []
    for event, data in events:
        if event is not None:
            lines.append(f"event: {event}")
        lines.append(f"data: {data if isinstance(data, str) else json.dumps(data)}")
        lines.append("")
    return httpx.Response(
        200, headers={"content-type": "text/event-stream"}, content=("\n".join(lines) + "\n")
    )


def _openai_response(
    req: ModelRequest, reply: Reply, ids: list[str], digest: str, stream: bool
) -> httpx.Response:
    calls = [
        {"id": i, "type": "function", "function": {"name": n, "arguments": json.dumps(a)}}
        for i, (n, a) in zip(ids, reply.tool_calls, strict=True)
    ]
    finish = "tool_calls" if calls else "stop"
    prompt, completion = _usage_tokens(req, reply)
    base = {"id": f"chatcmpl-{digest}", "created": 0, "model": req.model}
    if not stream:
        message: dict[str, Any] = {"role": "assistant", "content": reply.text or None}
        if calls:
            message["tool_calls"] = calls
        return httpx.Response(
            200,
            json={
                **base,
                "object": "chat.completion",
                "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                "usage": {
                    "prompt_tokens": prompt,
                    "completion_tokens": completion,
                    "total_tokens": prompt + completion,
                },
            },
        )
    chunk = {**base, "object": "chat.completion.chunk"}
    delta: dict[str, Any] = {"role": "assistant", "content": reply.text or None}
    if calls:
        delta["tool_calls"] = [{"index": k, **c} for k, c in enumerate(calls)]
    return _sse(
        [
            (None, {**chunk, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}),
            (None, {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}),
            (None, "[DONE]"),
        ]
    )


def _anthropic_response(
    req: ModelRequest, reply: Reply, ids: list[str], digest: str, stream: bool
) -> httpx.Response:
    blocks: list[dict[str, Any]] = []
    if reply.text:
        blocks.append({"type": "text", "text": reply.text})
    for i, (name, args) in zip(ids, reply.tool_calls, strict=True):
        blocks.append(
            {"type": "tool_use", "id": i.replace("call_", "toolu_"), "name": name, "input": args}
        )
    stop = "tool_use" if reply.tool_calls else "end_turn"
    prompt, completion = _usage_tokens(req, reply)
    message = {
        "id": f"msg_{digest}",
        "type": "message",
        "role": "assistant",
        "model": req.model,
        "content": blocks,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": prompt, "output_tokens": completion},
    }
    if not stream:
        return httpx.Response(200, json=message)
    events: list[tuple[str | None, Any]] = [
        (
            "message_start",
            {
                "type": "message_start",
                "message": {
                    **message,
                    "content": [],
                    "stop_reason": None,
                    "usage": {"input_tokens": prompt, "output_tokens": 1},
                },
            },
        )
    ]
    for index, block in enumerate(blocks):
        start: dict[str, Any]
        delta: dict[str, Any]
        if block["type"] == "text":
            start = {"type": "text", "text": ""}
            delta = {"type": "text_delta", "text": block["text"]}
        else:
            start = {"type": "tool_use", "id": block["id"], "name": block["name"], "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
        events += [
            (
                "content_block_start",
                {"type": "content_block_start", "index": index, "content_block": start},
            ),
            (
                "content_block_delta",
                {"type": "content_block_delta", "index": index, "delta": delta},
            ),
            ("content_block_stop", {"type": "content_block_stop", "index": index}),
        ]
    events += [
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": stop, "stop_sequence": None},
                "usage": {"output_tokens": completion},
            },
        ),
        ("message_stop", {"type": "message_stop"}),
    ]
    return _sse(events)
