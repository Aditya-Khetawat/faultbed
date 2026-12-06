"""The LLM and tool boundary: cassettes, a scripted model and tool-call tracking."""

from faultbed.llm.cassette import Cassette, CassetteMiss, CassetteTransport, recording
from faultbed.llm.scripted import Message, ModelRequest, Reply, ScriptedModel, ToolCall
from faultbed.llm.tools import ToolCallRecord, tool

__all__ = [
    "Cassette",
    "CassetteMiss",
    "CassetteTransport",
    "Message",
    "ModelRequest",
    "Reply",
    "ScriptedModel",
    "ToolCall",
    "ToolCallRecord",
    "recording",
    "tool",
]
