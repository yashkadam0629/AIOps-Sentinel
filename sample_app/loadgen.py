"""Steady background traffic for ShopStack so metrics carry real signal."""

from __future__ import annotations

import asyncio
import os
import random

import httpx

ORDERS = os.environ.get("ORDERS_URL", "http://orders-api:8000")
PAYMENT = os.environ.get("PAYMENT_URL", "http://payment-api:8000")
AUTH = os.environ.get("AUTH_URL", "http://auth-service:8000")
RPS = float(os.environ.get("LOAD_RPS", "12"))


async def one(client: httpx.AsyncClient) -> None:
    roll = random.random()
    try:
        if roll < 0.5:
            await client.get(f"{ORDERS}/v1/orders")
        elif roll < 0.85:
            await client.post(f"{PAYMENT}/v1/pay")
        else:
            await client.post(f"{AUTH}/v1/token/validate")
    except httpx.HTTPError:
        pass


async def main() -> None:
    async with httpx.AsyncClient(timeout=10) as client:
        while True:
            asyncio.create_task(one(client))
            await asyncio.sleep(random.expovariate(RPS))


if __name__ == "__main__":
    asyncio.run(main())
