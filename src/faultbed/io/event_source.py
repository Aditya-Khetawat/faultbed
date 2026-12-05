"""Webhook-style event source with at-least-once delivery (brief §5.6, ADR-0005).

``await source.emit(type, obj)`` records the object as the provider's current state and
schedules delivery of ``{"id", "type", "created", "data": {"object": obj}}`` as a POST to
``target``. Delivery retries non-2xx responses and errors with exponential backoff in
virtual time. Faults (``sim.faults.webhooks``): initial delay, reordering (extra delay, so
later events can overtake), duplicates (an independent second delivery of the same event,
which may overlap the first) and
drops (the first attempt never arrives).

The provider also serves the source of truth, so correct handlers can re-fetch instead of
trusting event order: ``GET https://<name>.provider.sim/objects/<id>``.
"""

from __future__ import annotations

import asyncio
import contextvars
import copy
import itertools
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from faultbed.sim import Sim

DELIVERY_TIMEOUT = 10.0


@dataclass
class Event:
    id: str
    type: str
    created: float
    object: dict[str, Any]
    deliveries: list[tuple[float, int | str]] = field(default_factory=list)
    delivered: bool = False

    def payload(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "created": self.created,
            "data": {"object": self.object},
        }


class EventSource:
    def __init__(self, sim: Sim, name: str, *, target: str) -> None:
        self._sim = sim
        self.name = name
        self.target = target
        self.host = f"{name}.provider.sim"
        self.events: list[Event] = []
        #: The provider's source of truth: latest state of every object, by id.
        self.objects: dict[str, dict[str, Any]] = {}
        self._ids = itertools.count(1)
        self._label = f"webhooks:{name}"
        sim.http.route(self.host, self._serve_api)

    def url(self, path: str = "/") -> str:
        return f"http://{self.host}{path}"

    # -- provider side ---------------------------------------------------------------------

    async def emit(self, type: str, obj: dict[str, Any]) -> Event:
        """Emit an event about ``obj`` (which should have an ``"id"``); returns immediately."""
        sim = self._sim
        snapshot = copy.deepcopy(obj)
        if "id" in snapshot:
            self.objects[str(snapshot["id"])] = copy.deepcopy(snapshot)
        event = Event(f"evt_{next(self._ids)}", type, sim.now, snapshot)
        self.events.append(event)
        sim.loop.record("webhook.emit", source=self.name, event=event.id, type=type)
        sim.mark_dirty()
        self._schedule(event, duplicate=False)
        await asyncio.sleep(0)
        return event

    def _schedule(self, event: Event, *, duplicate: bool) -> None:
        self._sim.work_started(self._label)
        # The provider is not a simulated process: a fresh context, never crashed.
        self._sim.loop.create_task(self._deliver(event, duplicate), context=contextvars.Context())

    async def _deliver(self, event: Event, duplicate: bool) -> None:
        sim = self._sim
        f = sim.faults.webhooks
        choices = sim.choices
        kind = f"webhooks.{self.name}"
        try:
            if not duplicate and choices.chance(f"{kind}.duplicate", f.duplicate):
                # Providers send the same event twice, sometimes in quick succession: the
                # copy is delivered independently and may overlap the original.
                sim.loop.record("fault.webhook_duplicate", source=self.name, event=event.id)
                self._schedule(event, duplicate=True)
            delay = choices.latency(f"{kind}.delay", f.delay)
            if choices.chance(f"{kind}.reorder", f.reorder):
                delay += choices.latency(f"{kind}.reorder_delay", f.reorder_delay)
                sim.loop.record(
                    "fault.webhook_reorder", source=self.name, event=event.id, delay=delay
                )
            await asyncio.sleep(delay)
            dropped = choices.chance(f"{kind}.drop", f.drop)
            ok = False
            for attempt in range(1, f.max_attempts + 1):
                if attempt == 1 and dropped:
                    sim.loop.record("fault.webhook_drop", source=self.name, event=event.id)
                    event.deliveries.append((sim.now, "dropped"))
                else:
                    status = await self._attempt(event, attempt, duplicate)
                    event.deliveries.append((sim.now, status))
                    ok = isinstance(status, int) and 200 <= status < 300
                if ok:
                    break
                await asyncio.sleep(f.backoff_base * 2 ** (attempt - 1))
            event.delivered = event.delivered or ok
            sim.loop.record(
                "webhook.done", source=self.name, event=event.id, ok=ok, duplicate=duplicate
            )
        finally:
            sim.work_finished(self._label)

    async def _attempt(self, event: Event, attempt: int, duplicate: bool) -> int | str:
        sim = self._sim
        request = httpx.Request(
            "POST",
            self.target,
            json=event.payload(),
            headers={"x-event-id": event.id, "x-delivery-attempt": str(attempt)},
            extensions={"timeout": {"read": DELIVERY_TIMEOUT}},
        )
        sim.loop.record(
            "webhook.attempt",
            source=self.name,
            event=event.id,
            type=event.type,
            attempt=attempt,
            duplicate=duplicate,
        )
        try:
            response = await sim.http.handle(request)
        except httpx.HTTPError as exc:
            return type(exc).__name__
        return response.status_code

    # -- the provider's API (source of truth) ----------------------------------------------

    async def _serve_api(self, request: httpx.Request) -> httpx.Response:
        parts = request.url.path.strip("/").split("/")
        if request.method == "GET" and len(parts) == 2 and parts[0] == "objects":
            obj = self.objects.get(parts[1])
            if obj is None:
                return httpx.Response(404, json={"error": "not found"})
            return httpx.Response(200, json=obj)
        return httpx.Response(404, json={"error": f"no route {request.method} {request.url.path}"})
