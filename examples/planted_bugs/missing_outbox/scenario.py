"""Scenario: two people sign up; the API worker may crash at any database operation."""

from __future__ import annotations

import asyncio
import json
from types import ModuleType
from typing import Any

import httpx

from faultbed import Check, Sim, SimConfig
from faultbed.faults import DbFaults, Faults

CONFIG = SimConfig(faults=Faults(db=DbFaults(crash_before_effect=0.08, crash_after_effect=0.04)))
EMAILS = ("ann@example.com", "bob@example.com")


def make_main(impl: ModuleType) -> Any:
    async def main(sim: Sim) -> None:
        sim.db.executescript(impl.SCHEMA)
        sent: list[str] = []

        async def email_api(request: httpx.Request) -> httpx.Response:
            to = json.loads(request.content)["to"]
            sent.append(to)
            sim.effect(f"email:{to}")
            return httpx.Response(202, json={"queued": True})

        sim.http.route("email.sim", email_api)

        def no_email_without_a_user() -> None:
            users = {row[0] for row in sim.db.rows("select email from users")}
            ghosts = sorted(set(sent) - users)
            assert not ghosts, f"welcome email sent to {ghosts}, who never became users"

        sim.invariant(Check("no_email_without_a_user", no_email_without_a_user, "quiescence"))

        api = sim.asgi(lambda: impl.make_app(sim), workers=1)
        relay = impl.make_relay(sim)
        if relay is not None:
            sim.process("outbox-relay", relay)

        async def sign_up(email: str) -> None:
            async with api.client() as http:
                try:
                    await http.post("/signup", params={"email": email})
                except httpx.HTTPError:
                    pass  # the user gives up when the request fails

        await asyncio.gather(*(sign_up(e) for e in EMAILS))
        await sim.wait_until(lambda: sim.db.count("outbox", sent=0) == 0, timeout=300)
        await sim.run_until_quiet(max_virtual_time=300)

    return main
