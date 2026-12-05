"""A fake payment provider shared by planted bugs 5 and 6.

POST /charges {"order", "amount"} creates a charge after a processing delay chosen by the
simulation (sometimes longer than a client's timeout). Like real providers it honours an
``Idempotency-Key`` header: a repeated key returns the original charge. Every created
charge is recorded as the side effect ``charge:<order>``.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from faultbed import LatencyDist, Sim

PROCESSING = LatencyDist.uniform(0.1, 4.0, steps=40)


def install(sim: Sim, host: str = "payments.sim") -> dict[str, Any]:
    charges: dict[str, Any] = {}
    by_key: dict[str, dict[str, Any]] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method != "POST" or request.url.path != "/charges":
            return httpx.Response(404)
        body = json.loads(request.content)
        key = request.headers.get("idempotency-key")
        if key is not None and key in by_key:
            return httpx.Response(200, json=by_key[key])
        await asyncio.sleep(sim.choices.latency("payments.processing", PROCESSING))
        if key is not None and key in by_key:  # a concurrent request with the same key won
            return httpx.Response(200, json=by_key[key])
        charge = {"id": f"ch_{len(charges) + 1}", "order": body["order"], "amount": body["amount"]}
        charges[charge["id"]] = charge
        if key is not None:
            by_key[key] = charge
        sim.effect(f"charge:{body['order']}", charge=charge["id"])
        return httpx.Response(200, json=charge)

    sim.http.route(host, handler)
    return charges
