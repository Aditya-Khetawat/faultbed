"""Checkout client: FIXED.

Every attempt for the same order carries the same Idempotency-Key, so the provider
returns the original charge instead of creating a new one.
"""

from __future__ import annotations

import httpx

PAYMENTS = "http://payments.sim"


async def charge_order(order_id: str, amount: int) -> dict[str, str]:
    headers = {"Idempotency-Key": f"charge-{order_id}"}
    async with httpx.AsyncClient(base_url=PAYMENTS, timeout=2.0, headers=headers) as client:
        for attempt in range(3):
            try:
                r = await client.post("/charges", json={"order": order_id, "amount": amount})
                return dict(r.raise_for_status().json())
            except httpx.TimeoutException:
                if attempt == 2:
                    raise
    raise AssertionError("unreachable")
