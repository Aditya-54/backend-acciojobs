#!/usr/bin/env python
"""G2 Load Simulator: spawns moving riders (pinging every 5s) + concurrent orders
and verifies ZERO double assignment and ZERO capacity violations.

Usage:
  python scripts/simulate.py --url http://127.0.0.1:8000 --riders 100 --orders 200
  python scripts/simulate.py --url http://127.0.0.1:8000 --riders 100 --orders 300 --duration 120
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import math
import random
import time
from collections import Counter

import httpx


def sign_webhook(raw_body: bytes, secret: str) -> str:
    ts = int(time.time())
    sig = hmac.new(secret.encode("utf-8"), f"{ts}.".encode("utf-8") + raw_body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


async def run_simulation(
    *,
    base_url: str,
    num_riders: int,
    num_orders: int,
    num_restaurants: int,
    duration_seconds: float,
    rider_capacity: int,
    webhook_secret: str,
    ping_interval: float,
) -> None:
    base_lat, base_lng = 28.6139, 77.2090
    stop_event = asyncio.Event()
    assigned_by_order: dict[str, str] = {}
    active_by_rider: Counter[str] = Counter()
    errors: list[str] = []
    stats = Counter()
    lock = asyncio.Lock()

    limits = httpx.Limits(max_connections=200, max_keepalive_connections=100)
    async with httpx.AsyncClient(
        base_url=base_url.rstrip("/"), timeout=15.0, limits=limits, trust_env=False
    ) as client:
        # 1. Seed actors
        seed_resp = await client.post(
            "/api/eval/actors",
            json={
                "riders": num_riders,
                "restaurants": num_restaurants,
                "customers": min(num_orders, 50),
                "near": {"lat": base_lat, "lng": base_lng},
                "rider_capacity": rider_capacity,
            },
        )
        seed_resp.raise_for_status()
        actors = seed_resp.json()
        riders = actors["riders"]
        restaurants = actors["restaurants"]
        customers = actors["customers"]
        print(
            f"[seed] {len(riders)} riders (cap={rider_capacity}), "
            f"{len(restaurants)} restaurants, {len(customers)} customers"
        )

        # 2. Moving rider loops (ping every 5s + poll & accept offers + deliver)
        async def rider_loop(idx: int, rider: dict) -> None:
            rid = rider["id"]
            headers = {"Authorization": f"Bearer {rider['token']}"}
            lat = base_lat + random.uniform(-0.015, 0.015)
            lng = base_lng + random.uniform(-0.015, 0.015)
            angle = random.uniform(0, 2 * math.pi)
            carrying: list[tuple[str, float]] = []

            while not stop_event.is_set() or carrying:
                # Move rider slightly
                lat += 0.0005 * math.sin(angle)
                lng += 0.0005 * math.cos(angle)
                angle += random.uniform(-0.3, 0.3)

                try:
                    pr = await client.post(
                        f"/api/riders/{rid}/location",
                        headers=headers,
                        json={"lat": lat, "lng": lng, "ts": time.time()},
                    )
                    if pr.status_code == 200:
                        stats["pings_ok"] += 1
                    else:
                        stats["pings_err"] += 1

                    # Complete carried orders shortly after pickup
                    now_m = time.monotonic()
                    remaining_carry = []
                    for oid, due in carrying:
                        if now_m >= due:
                            dr = await client.post(
                                f"/api/orders/{oid}/status",
                                headers=headers,
                                json={"status": "DELIVERED"},
                            )
                            if dr.status_code == 200:
                                stats["delivered"] += 1
                                async with lock:
                                    active_by_rider[rid] = max(0, active_by_rider[rid] - 1)
                            else:
                                remaining_carry.append((oid, due + 1.0))
                        else:
                            remaining_carry.append((oid, due))
                    carrying = remaining_carry

                    # Check & accept pending offers
                    ofr = await client.get(f"/api/riders/{rid}/offers", headers=headers)
                    if ofr.status_code == 200:
                        for offer in ofr.json().get("offers", []):
                            ar = await client.post(
                                f"/api/riders/{rid}/offers/{offer['offer_id']}/accept",
                                headers=headers,
                            )
                            if ar.status_code == 200:
                                oid = offer["order_id"]
                                async with lock:
                                    if oid in assigned_by_order and assigned_by_order[oid] != rid:
                                        errors.append(
                                            f"DOUBLE ASSIGNMENT on {oid}: {assigned_by_order[oid]} vs {rid}"
                                        )
                                    assigned_by_order[oid] = rid
                                    active_by_rider[rid] += 1
                                    if active_by_rider[rid] > rider_capacity:
                                        errors.append(
                                            f"CAPACITY EXCEEDED on {rid}: {active_by_rider[rid]} > {rider_capacity}"
                                        )
                                stats["accepted"] += 1
                                # Immediately pick up
                                pkr = await client.post(
                                    f"/api/orders/{oid}/status",
                                    headers=headers,
                                    json={"status": "PICKED_UP"},
                                )
                                if pkr.status_code == 200:
                                    stats["picked_up"] += 1
                                    carrying.append((oid, time.monotonic() + random.uniform(2.0, 5.0)))
                            elif ar.status_code == 409:
                                stats["accept_conflict_409"] += 1
                except Exception as exc:
                    stats["rider_exc"] += 1
                    if len(errors) < 10:
                        errors.append(f"rider {rid} error: {exc}")

                if stop_event.is_set() and not carrying:
                    break
                await asyncio.sleep(ping_interval)

        # 3. Order creator wave
        async def submit_order(i: int) -> None:
            cust = customers[i % len(customers)]
            rest = restaurants[i % len(restaurants)]
            total = round(random.uniform(150.0, 750.0), 2)
            c_headers = {"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": f"sim-{int(time.time())}-{i}"}
            r_headers = {"Authorization": f"Bearer {rest['token']}"}

            cr = await client.post(
                "/api/orders",
                headers=c_headers,
                json={
                    "restaurant_id": rest["id"],
                    "total": total,
                    "delivery_lat": base_lat + random.uniform(-0.02, 0.02),
                    "delivery_lng": base_lng + random.uniform(-0.02, 0.02),
                },
            )
            if cr.status_code not in (200, 201):
                stats["orders_err"] += 1
                return
            oid = cr.json()["id"]
            stats["orders_created"] += 1

            raw = json.dumps(
                {"id": f"evt_sim_{oid}", "type": "payment.succeeded", "data": {"order_id": oid, "amount": total}}
            ).encode("utf-8")
            wr = await client.post(
                "/api/payments/webhook",
                content=raw,
                headers={"Content-Type": "application/json", "X-Signature": sign_webhook(raw, webhook_secret)},
            )
            if wr.status_code != 200:
                stats["pay_err"] += 1
                return
            stats["paid"] += 1

            await client.post(f"/api/orders/{oid}/status", headers=r_headers, json={"status": "ACCEPTED"})
            await client.post(f"/api/orders/{oid}/status", headers=r_headers, json={"status": "READY"})
            stats["ready"] += 1

        t_start = time.monotonic()
        rider_tasks = [asyncio.create_task(rider_loop(i, r)) for i, r in enumerate(riders)]

        # Pace orders evenly across duration_seconds (or quickly if duration=0)
        pace = duration_seconds / max(1, num_orders)
        order_tasks = []
        for i in range(num_orders):
            order_tasks.append(asyncio.create_task(submit_order(i)))
            if pace > 0:
                await asyncio.sleep(pace)

        await asyncio.gather(*order_tasks)
        print(f"[orders] submitted {stats['ready']}/{num_orders} READY orders in {time.monotonic() - t_start:.1f}s")

        # Give dispatch + riders time to finish deliveries
        deadline = time.monotonic() + 45.0
        while time.monotonic() < deadline and stats["delivered"] < stats["ready"]:
            await asyncio.sleep(1.0)

        stop_event.set()
        await asyncio.gather(*rider_tasks, return_exceptions=True)

    print("\n=== SIMULATION SUMMARY ===")
    for k in sorted(stats):
        print(f"  {k}: {stats[k]}")
    print(f"  unique_assigned_orders: {len(assigned_by_order)}")
    print(f"  errors: {len(errors)}")
    for e in errors[:10]:
        print(f"    - {e}")
    if any("DOUBLE ASSIGNMENT" in e or "CAPACITY EXCEEDED" in e for e in errors):
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description="Tomato delivery load simulator")
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="API base URL")
    parser.add_argument("--riders", type=int, default=100)
    parser.add_argument("--orders", type=int, default=200)
    parser.add_argument("--restaurants", type=int, default=10)
    parser.add_argument("--duration", type=float, default=20.0, help="Seconds over which orders arrive")
    parser.add_argument("--capacity", type=int, default=2)
    parser.add_argument("--ping-interval", type=float, default=5.0)
    parser.add_argument("--webhook-secret", default="whsec_aiopen_r2_test")
    args = parser.parse_args()

    asyncio.run(
        run_simulation(
            base_url=args.url,
            num_riders=args.riders,
            num_orders=args.orders,
            num_restaurants=args.restaurants,
            duration_seconds=args.duration,
            rider_capacity=args.capacity,
            webhook_secret=args.webhook_secret,
            ping_interval=args.ping_interval,
        )
    )


if __name__ == "__main__":
    main()
