"""The scripted support model used for offline recording and for exploration."""

from __future__ import annotations

import re

from faultbed.llm import ModelRequest, Reply

TICKETS = [
    {"id": "t-1", "text": "Please refund order o-1 (amount 25)."},
    {"id": "t-2", "text": "Refund order o-2, amount 40, it arrived broken."},
]


def support_policy(req: ModelRequest) -> Reply:
    """Refund the order named in the ticket once, then confirm."""
    if req.called("send_refund"):
        return Reply.text(f"Done: refund {req.result_of('send_refund')} issued.")
    match = re.search(r"order (o-\d+).*?amount (\d+)", req.user_text())
    if match is None:
        return Reply.text("I could not find an order number in your message.")
    return Reply.tool("send_refund", order_id=match.group(1), amount=int(match.group(2)))
