"""At-least-once message queue with visibility timeout and ack (brief §5.6, ADR-0005).

``receive()`` hands out the oldest visible message and hides it for the visibility timeout.
``ack(receipt)`` deletes it; an un-acked message becomes visible again (redelivery). Faults:
duplicate delivery and reordering on send. Every call is one ``Sim.io`` operation.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from faultbed.sim import Sim


@dataclass
class Message:
    id: str
    body: Any
    #: How many times this message has been handed out (1 on first delivery).
    receive_count: int
    #: Opaque token for ack(); changes on every delivery.
    receipt: str


@dataclass
class _Entry:
    id: str
    body: Any
    visible_at: float
    seq: int
    receive_count: int = 0
    receipt: str | None = None


class SimQueue:
    def __init__(self, sim: Sim, name: str, *, visibility_timeout: float) -> None:
        self._sim = sim
        self.name = name
        self.visibility_timeout = visibility_timeout
        self._entries: dict[str, _Entry] = {}
        self._ids = itertools.count(1)
        self._seq = itertools.count()
        self._receipts = itertools.count(1)
        self._label = f"queue:{name}"

    # -- inspection (not simulated I/O) --------------------------------------------------

    def __len__(self) -> int:
        """Messages not yet acked (visible or in flight)."""
        return len(self._entries)

    @property
    def kind(self) -> str:
        return f"queue.{self.name}"

    # -- simulated operations --------------------------------------------------------------

    async def send(self, body: Any) -> str:
        def op() -> str:
            msg_id = f"{self.name}-{next(self._ids)}"
            seq = next(self._seq)
            if self._entries and self._sim.choices.chance(
                f"{self.kind}.reorder", self._sim.faults.queue.reorder
            ):
                seq = min(e.seq for e in self._entries.values()) - 1
                self._sim.loop.record("fault.queue_reorder", queue=self.name, message=msg_id)
            self._entries[msg_id] = _Entry(msg_id, body, visible_at=self._sim.now, seq=seq)
            self._sim.work_started(self._label)
            return msg_id

        return await self._sim.io(f"{self.kind}.send", op, self._sim.faults.queue)

    async def receive(self) -> Message | None:
        """The oldest visible message, now hidden for the visibility timeout; or None."""

        def op() -> Message | None:
            now = self._sim.now
            visible = [e for e in self._entries.values() if e.visible_at <= now]
            if not visible:
                return None
            entry = min(visible, key=lambda e: e.seq)
            duplicate = self._sim.choices.chance(
                f"{self.kind}.duplicate", self._sim.faults.queue.duplicate
            )
            # A duplicate delivery leaves the message visible, so another receive gets it too.
            if not duplicate:
                entry.visible_at = now + self.visibility_timeout
            else:
                self._sim.loop.record("fault.queue_duplicate", queue=self.name, message=entry.id)
            entry.receive_count += 1
            entry.receipt = f"r{next(self._receipts)}"
            return Message(entry.id, entry.body, entry.receive_count, entry.receipt)

        return await self._sim.io(f"{self.kind}.receive", op, self._sim.faults.queue)

    async def ack(self, message: Message) -> bool:
        """Delete the message if ``message.receipt`` is its latest receipt. False if stale."""

        def op() -> bool:
            entry = self._entries.get(message.id)
            if entry is None or entry.receipt != message.receipt:
                return False
            del self._entries[message.id]
            self._sim.work_finished(self._label)
            return True

        return await self._sim.io(f"{self.kind}.ack", op, self._sim.faults.queue)

    async def extend(self, message: Message, seconds: float) -> bool:
        """Push the message's visibility timeout ``seconds`` past now (heartbeat)."""

        def op() -> bool:
            entry = self._entries.get(message.id)
            if entry is None or entry.receipt != message.receipt:
                return False
            entry.visible_at = self._sim.now + seconds
            return True

        return await self._sim.io(f"{self.kind}.extend", op, self._sim.faults.queue)
