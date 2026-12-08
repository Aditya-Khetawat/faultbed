"""Helpers shared by the hunting harnesses."""

from __future__ import annotations

from faultbed.llm import ModelRequest


def validate_conversation(req: ModelRequest) -> str | None:
    """The OpenAI Chat Completions API's tool-call rules, as it enforces them."""
    pending: list[str] = []
    for m in req.messages:
        if m.role == "assistant":
            if pending:
                return f"assistant turn while tool calls {pending} have no result"
            pending = [c.id for c in m.tool_calls]
        elif m.role == "tool":
            if m.tool_call_id not in pending:
                return f"tool result for a call that is not pending: {m.tool_call_id}"
            pending.remove(m.tool_call_id)  # type: ignore[arg-type]
        elif m.role in ("user", "system") and pending:
            return f"{m.role} message while tool calls {pending} have no result"
    if pending:
        return f"request sent with unanswered tool calls {pending}"
    return None
