"""Checkout client: BUGGY.

On a timeout it retries the charge request. The timed-out request may still complete on
the payment provider's side, and without an idempotency key the retry is a second charge.
"""

from __future__ import annotations

import httpx

PAYMENTS = "http://payments.sim"


async def charge_order(order_id: str, amount: int) -> dict[str, str]:
    async with httpx.AsyncClient(base_url=PAYMENTS, timeout=2.0) as client:
        for attempt in range(3):
            try:
                r = await client.post("/charges", json={"order": order_id, "amount": amount})
                return dict(r.raise_for_status().json())
            except httpx.TimeoutException:
                if attempt == 2:
                    raise
    raise AssertionError("unreachable")
