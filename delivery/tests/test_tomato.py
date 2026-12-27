from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import patch

from django.test import AsyncClient, Client, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from core.location_store import clear_location_store, get_rider_location, set_rider_last_seen_ts, update_rider_location
from core.queue import clear_dispatch_queue
from core.rate_limit import clear_rate_limits
from core.realtime import hub
from delivery.dispatch import dispatch_single_order, expire_stale_offers, run_dispatch_cycle
from delivery.models import (
    Actor,
    DispatchOffer,
    OfferStatus,
    Order,
    OrderAssignment,
    OrderStatus,
    OutboxEvent,
    OutboxStatus,
    PaymentStatus,
)
from delivery.services import accept_dispatch_offer, db_now


def _sign_webhook(body_bytes: bytes, secret: str = "whsec_aiopen_r2_test", ts: int | None = None) -> str:
    t = int(time.time()) if ts is None else ts
    sig = hmac.new(secret.encode("utf-8"), f"{t}.".encode("utf-8") + body_bytes, hashlib.sha256).hexdigest()
    return f"t={t},v1={sig}"


def _auth(token: str) -> dict[str, str]:
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def _reset_ephemeral() -> None:
    clear_location_store()
    clear_dispatch_queue()
    clear_rate_limits()


@override_settings(
    ENABLE_EVAL_HOOKS=True,
    PAYMENT_WEBHOOK_SECRET="whsec_aiopen_r2_test",
    PAYMENT_WEBHOOK_TOLERANCE_SECONDS=300,
    RATE_LIMIT_ENABLED=True,
    REDIS_URL="",
    GPS_MAX_SPEED_MPS=0,
)
class TomatoAPIEndToEndTests(TestCase):
    def setUp(self) -> None:
        _reset_ephemeral()
        self.client = Client()

    def _seed(self, riders=2, restaurants=1, customers=1, cap=2, lat=28.6139, lng=77.2090):
        resp = self.client.post(
            "/api/eval/actors",
            data=json.dumps(
                {
                    "riders": riders,
                    "restaurants": restaurants,
                    "customers": customers,
                    "near": {"lat": lat, "lng": lng},
                    "rider_capacity": cap,
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 201, resp.content)
        return resp.json()

    def _place_order(self, cust_token: str, rest_id: str, key: str, total: float = 350.0, **extra):
        payload = {"restaurant_id": rest_id, "total": total, **extra}
        return self.client.post(
            "/api/orders",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=key,
            **_auth(cust_token),
        )

    def _pay_order(self, order_id: str, amount: float, event_id: str = "evt_1", secret: str = "whsec_aiopen_r2_test", ts: int | None = None):
        raw = json.dumps(
            {"id": event_id, "type": "payment.succeeded", "data": {"order_id": order_id, "amount": amount}}
        ).encode("utf-8")
        sig = _sign_webhook(raw, secret=secret, ts=ts)
        return self.client.post(
            "/api/payments/webhook",
            data=raw,
            content_type="application/json",
            HTTP_X_SIGNATURE=sig,
        )

    def test_m1_auth_roles_validation_and_error_format(self):
        # Missing auth returns consistent error JSON
        r = self.client.get("/api/orders/does-not-exist")
        self.assertEqual(r.status_code, 401)
        body = r.json()
        self.assertIn("error", body)
        self.assertEqual(body["error"]["code"], "UNAUTHORIZED")

        actors = self._seed(riders=1, restaurants=1, customers=2)
        c1, c2 = actors["customers"]
        rest = actors["restaurants"][0]
        rider = actors["riders"][0]

        # Customer cannot update another customer's order (IDOR)
        order = self._place_order(c1["token"], rest["id"], "k-idor").json()
        r2 = self.client.get(f"/api/orders/{order['id']}", **_auth(c2["token"]))
        self.assertEqual(r2.status_code, 403)
        self.assertEqual(r2.json()["error"]["code"], "FORBIDDEN")

        # Rider cannot create orders
        r3 = self._place_order(rider["token"], rest["id"], "k-bad-role")
        self.assertEqual(r3.status_code, 403)

        # Invalid coordinates rejected
        r4 = self.client.post(
            f"/api/riders/{rider['id']}/location",
            data=json.dumps({"lat": 999.0, "lng": 77.2}),
            content_type="application/json",
            **_auth(rider["token"]),
        )
        self.assertEqual(r4.status_code, 400)
        self.assertEqual(r4.json()["error"]["code"], "VALIDATION_ERROR")

        # OpenAPI docs & schema available with ALL 13 endpoints (including SSE /track)
        self.assertEqual(self.client.get("/docs").status_code, 200)
        schema_resp = self.client.get("/api/schema?format=json")
        self.assertEqual(schema_resp.status_code, 200)
        schema = schema_resp.json()
        self.assertIn("/api/orders/{order_id}/track", schema["paths"])
        self.assertIn("ErrorEnvelope", schema["components"]["schemas"])
        self.assertGreaterEqual(len(schema["paths"]), 13)
        # Concrete example present on order detail and SSE track
        self.assertIn(
            "example",
            schema["paths"]["/api/orders/{order_id}"]["get"]["responses"]["200"]["content"]["application/json"],
        )
        self.assertIn(
            "text/event-stream",
            schema["paths"]["/api/orders/{order_id}/track"]["get"]["responses"]["200"]["content"],
        )

    def test_eval_hook_respects_env_flag(self):
        with override_settings(ENABLE_EVAL_HOOKS=False):
            r = self.client.post(
                "/api/eval/actors",
                data=json.dumps({"riders": 1, "restaurants": 1, "customers": 1, "near": {"lat": 28.6, "lng": 77.2}}),
                content_type="application/json",
            )
            self.assertEqual(r.status_code, 404)
            self.assertEqual(r.json()["error"]["code"], "EVAL_HOOKS_DISABLED")

    def test_m2_idempotency_and_body_hash_conflict(self):
        actors = self._seed()
        c = actors["customers"][0]
        rest = actors["restaurants"][0]

        # Missing Idempotency-Key rejected
        no_key = self.client.post(
            "/api/orders",
            data=json.dumps({"restaurant_id": rest["id"], "total": 250}),
            content_type="application/json",
            **_auth(c["token"]),
        )
        self.assertEqual(no_key.status_code, 400)
        self.assertEqual(no_key.json()["error"]["code"], "MISSING_IDEMPOTENCY_KEY")

        r1 = self._place_order(c["token"], rest["id"], "idem-42", total=350.0)
        r2 = self._place_order(c["token"], rest["id"], "idem-42", total=350.0)
        self.assertEqual(r1.status_code, 201)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r1.json()["id"], r2.json()["id"])
        self.assertEqual(r1.json()["status"], "PLACED")
        self.assertEqual(r1.json()["total"], 350.0)
        self.assertEqual(Order.objects.count(), 1)

        # Reusing same Idempotency-Key with DIFFERENT payload is rejected (409)!
        conflict = self._place_order(c["token"], rest["id"], "idem-42", total=999.0)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["error"]["code"], "IDEMPOTENCY_KEY_CONFLICT")

    def test_m2_m6_payment_gate_signature_replay_amount_and_cancel_edge_cases(self):
        actors = self._seed()
        c = actors["customers"][0]
        rest = actors["restaurants"][0]
        order = self._place_order(c["token"], rest["id"], "pay-1", total=499.0).json()
        oid = order["id"]

        # Cannot ACCEPT before payment succeeds
        blocked = self.client.post(
            f"/api/orders/{oid}/status",
            data=json.dumps({"status": "ACCEPTED"}),
            content_type="application/json",
            **_auth(rest["token"]),
        )
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(blocked.json()["error"]["code"], "PAYMENT_REQUIRED")

        # Forged signature rejected
        forged = self._pay_order(oid, 499.0, event_id="evt_forged", secret="wrong_secret")
        self.assertEqual(forged.status_code, 401)
        self.assertEqual(forged.json()["error"]["code"], "INVALID_SIGNATURE")

        # Replayed / stale timestamp rejected
        stale = self._pay_order(oid, 499.0, event_id="evt_stale", ts=int(time.time()) - 999)
        self.assertEqual(stale.status_code, 401)
        self.assertEqual(stale.json()["error"]["code"], "WEBHOOK_REPLAY_EXPIRED")

        # Wrong amount rejected
        underpaid = self._pay_order(oid, 1.0, event_id="evt_cheap")
        self.assertEqual(underpaid.status_code, 400)
        self.assertEqual(underpaid.json()["error"]["code"], "PAYMENT_AMOUNT_MISMATCH")

        # Valid webhook succeeds
        ok = self._pay_order(oid, 499.0, event_id="evt_good")
        self.assertEqual(ok.status_code, 200)
        self.assertTrue(ok.json()["processed"])

        # Duplicate webhook event_id returns 200 safely (idempotent)
        dup = self._pay_order(oid, 499.0, event_id="evt_good")
        self.assertEqual(dup.status_code, 200)
        self.assertFalse(dup.json()["processed"])
        self.assertEqual(dup.json()["status"], "duplicate")

        # Illegal jump PLACED -> READY rejected
        bad_jump = self.client.post(
            f"/api/orders/{oid}/status",
            data=json.dumps({"status": "READY"}),
            content_type="application/json",
            **_auth(rest["token"]),
        )
        self.assertEqual(bad_jump.status_code, 409)
        self.assertEqual(bad_jump.json()["error"]["code"], "INVALID_STATE_TRANSITION")

        # Legal: PLACED -> ACCEPTED -> READY writes OutboxEvent atomically
        acc = self.client.post(
            f"/api/orders/{oid}/status",
            data=json.dumps({"status": "ACCEPTED"}),
            content_type="application/json",
            **_auth(rest["token"]),
        )
        self.assertEqual(acc.status_code, 200)
        ready = self.client.post(
            f"/api/orders/{oid}/status",
            data=json.dumps({"status": "READY"}),
            content_type="application/json",
            **_auth(rest["token"]),
        )
        self.assertEqual(ready.status_code, 200)
        self.assertTrue(OutboxEvent.objects.filter(order_id=oid, status=OutboxStatus.PENDING).exists())

        # Late payment after cancellation -> REFUND_REQUIRED, does NOT resurrect order
        order2 = self._place_order(c["token"], rest["id"], "pay-cancel", total=200.0).json()
        self.client.post(
            f"/api/orders/{order2['id']}/status",
            data=json.dumps({"status": "CANCELLED", "reason": "changed mind"}),
            content_type="application/json",
            **_auth(c["token"]),
        )
        late_pay = self._pay_order(order2["id"], 200.0, event_id="evt_late_cancel")
        self.assertEqual(late_pay.status_code, 200)
        self.assertEqual(late_pay.json()["outcome"], "refund_required_order_cancelled")
        o2 = Order.objects.get(id=order2["id"])
        self.assertEqual(o2.status, OrderStatus.CANCELLED)
        self.assertEqual(o2.payment_status, PaymentStatus.REFUND_REQUIRED)

    def test_m3_offline_rider_and_gps_hygiene(self):
        actors = self._seed(riders=2, restaurants=1, customers=1)
        r1, r2 = actors["riders"]
        c = actors["customers"][0]
        rest = actors["restaurants"][0]

        # Make r1 offline (simulate 120s of silence since its last ping)
        set_rider_last_seen_ts(r1["id"], time.time() - 120)
        # Keep r2 online
        update_rider_location(rider_id=r2["id"], lat=28.6180, lng=77.2100, client_ts=time.time())

        self.assertFalse(get_rider_location(r1["id"]).is_online)
        self.assertTrue(get_rider_location(r2["id"]).is_online)

        # Out-of-order ping is rejected cleanly
        ooo = self.client.post(
            f"/api/riders/{r2['id']}/location",
            data=json.dumps({"lat": 28.6000, "lng": 77.2000, "ts": time.time() - 30}),
            content_type="application/json",
            **_auth(r2["token"]),
        )
        self.assertEqual(ooo.status_code, 200)
        self.assertFalse(ooo.json()["accepted"])
        self.assertEqual(ooo.json()["reason"], "out_of_order_timestamp")

        # GPS impossible-jump check when GPS_MAX_SPEED_MPS is enabled
        with override_settings(GPS_MAX_SPEED_MPS=25.0):
            now_ts = time.time()
            update_rider_location(rider_id=r2["id"], lat=28.6180, lng=77.2100, client_ts=now_ts)
            jump = self.client.post(
                f"/api/riders/{r2['id']}/location",
                data=json.dumps({"lat": 29.0000, "lng": 77.8000, "ts": now_ts + 2.0}),
                content_type="application/json",
                **_auth(r2["token"]),
            )
            self.assertEqual(jump.status_code, 200)
            self.assertFalse(jump.json()["accepted"])
            self.assertEqual(jump.json()["reason"], "outlier_impossible_jump")

        # Dispatch skips offline r1 and offers to online r2!
        order = self._place_order(c["token"], rest["id"], "off-1", total=300.0).json()
        self._pay_order(order["id"], 300.0, event_id="evt_off")
        self.client.post(f"/api/orders/{order['id']}/status", json.dumps({"status": "ACCEPTED"}), content_type="application/json", **_auth(rest["token"]))
        self.client.post(f"/api/orders/{order['id']}/status", json.dumps({"status": "READY"}), content_type="application/json", **_auth(rest["token"]))

        run_dispatch_cycle()
        r1_offers = self.client.get(f"/api/riders/{r1['id']}/offers", **_auth(r1["token"])).json()["offers"]
        r2_offers = self.client.get(f"/api/riders/{r2['id']}/offers", **_auth(r2["token"])).json()["offers"]
        self.assertEqual(len(r1_offers), 0)
        self.assertEqual(len(r2_offers), 1)

    def test_m4_offer_timeout_moves_to_next_rider_and_blocks_late_accept(self):
        actors = self._seed(riders=2, restaurants=1, customers=1)
        r1, r2 = actors["riders"]
        c = actors["customers"][0]
        rest = actors["restaurants"][0]

        order = self._place_order(c["token"], rest["id"], "exp-1", total=400.0).json()
        oid = order["id"]
        self._pay_order(oid, 400.0, event_id="evt_exp")
        self.client.post(f"/api/orders/{oid}/status", json.dumps({"status": "ACCEPTED"}), content_type="application/json", **_auth(rest["token"]))
        self.client.post(f"/api/orders/{oid}/status", json.dumps({"status": "READY"}), content_type="application/json", **_auth(rest["token"]))

        run_dispatch_cycle()
        first_offer = DispatchOffer.objects.get(order_id=oid, status=OfferStatus.PENDING)

        # Simulate timeout passing (even BEFORE sweeper marks it EXPIRED!)
        DispatchOffer.objects.filter(id=first_offer.id).update(expires_at=timezone.now() - timedelta(seconds=1))

        # Late accept is atomically rejected with 409 OFFER_EXPIRED
        late = self.client.post(
            f"/api/riders/{first_offer.rider_id}/offers/{first_offer.id}/accept",
            content_type="application/json",
            **_auth(r1["token"] if first_offer.rider_id == r1["id"] else r2["token"]),
        )
        self.assertEqual(late.status_code, 409)
        self.assertEqual(late.json()["error"]["code"], "OFFER_EXPIRED")

        # Next dispatch cycle moves order to the OTHER rider!
        run_dispatch_cycle()
        second_offer = DispatchOffer.objects.get(order_id=oid, status=OfferStatus.PENDING)
        self.assertNotEqual(second_offer.rider_id, first_offer.rider_id)

        # Second rider accepts & completes full lifecycle READY -> PICKED_UP -> DELIVERED
        tok2 = r1["token"] if second_offer.rider_id == r1["id"] else r2["token"]
        acc = self.client.post(
            f"/api/riders/{second_offer.rider_id}/offers/{second_offer.id}/accept",
            content_type="application/json",
            **_auth(tok2),
        )
        self.assertEqual(acc.status_code, 200)
        picked = self.client.post(f"/api/orders/{oid}/status", json.dumps({"status": "PICKED_UP"}), content_type="application/json", **_auth(tok2))
        self.assertEqual(picked.status_code, 200)
        delivered = self.client.post(f"/api/orders/{oid}/status", json.dumps({"status": "DELIVERED"}), content_type="application/json", **_auth(tok2))
        self.assertEqual(delivered.status_code, 200)
        # Rider capacity freed back to 0
        self.assertEqual(Actor.objects.get(id=second_offer.rider_id).active_orders_count, 0)

    def test_m7_ai_support_grounded_and_delay_classification(self):
        actors = self._seed(riders=1, restaurants=1, customers=2)
        c1, c2 = actors["customers"]
        rest = actors["restaurants"][0]
        rider = actors["riders"][0]

        order = self._place_order(c1["token"], rest["id"], "ai-1", total=275.0).json()
        oid = order["id"]

        # Unpaid order -> PAYMENT_PENDING
        resp = self.client.post(
            "/api/support/ask",
            data=json.dumps({"order_id": oid, "question": "Where is my order?"}),
            content_type="application/json",
            **_auth(c1["token"]),
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["grounded"])
        self.assertEqual(body["order_status"], "PLACED")
        self.assertEqual(body["delay_reason"], "PAYMENT_PENDING")
        self.assertEqual(len(body["tool_calls"]), 3)

        # IDOR protection: c2 cannot ask AI about c1's order
        idor = self.client.post(
            "/api/support/ask",
            data=json.dumps({"order_id": oid, "question": "Where is it?"}),
            content_type="application/json",
            **_auth(c2["token"]),
        )
        self.assertEqual(idor.status_code, 403)

        # Non-existent order -> 404, never invents status
        missing = self.client.post(
            "/api/support/ask",
            data=json.dumps({"order_id": "ord_nope", "question": "Where is it?"}),
            content_type="application/json",
            **_auth(c1["token"]),
        )
        self.assertEqual(missing.status_code, 404)

        # Rider goes offline AFTER PICKED_UP -> RIDER_OFFLINE flagged for ops
        self._pay_order(oid, 275.0, event_id="evt_ai")
        self.client.post(f"/api/orders/{oid}/status", json.dumps({"status": "ACCEPTED"}), content_type="application/json", **_auth(rest["token"]))
        self.client.post(f"/api/orders/{oid}/status", json.dumps({"status": "READY"}), content_type="application/json", **_auth(rest["token"]))
        run_dispatch_cycle()
        off = DispatchOffer.objects.get(order_id=oid, status=OfferStatus.PENDING)
        self.client.post(f"/api/riders/{rider['id']}/offers/{off.id}/accept", content_type="application/json", **_auth(rider["token"]))
        self.client.post(f"/api/orders/{oid}/status", json.dumps({"status": "PICKED_UP"}), content_type="application/json", **_auth(rider["token"]))
        # Simulate rider going silent for 120s AFTER picking up the food!
        set_rider_last_seen_ts(rider["id"], time.time() - 120)

        resp2 = self.client.post(
            "/api/support/ask",
            data=json.dumps({"order_id": oid, "question": "Why is it late?"}),
            content_type="application/json",
            **_auth(c1["token"]),
        )
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(resp2.json()["delay_reason"], "RIDER_OFFLINE")
        self.assertIn("PICKED_UP", resp2.json()["answer"])

    def test_bonus_rate_limiting_and_route_detour_batching(self):
        actors = self._seed(riders=1, restaurants=1, customers=1, cap=2)
        c = actors["customers"][0]
        rest = actors["restaurants"][0]
        rider = actors["riders"][0]

        # Batching: Order 1 assigned to rider (capacity=2), Order 2 close along same route gets batched!
        o1 = self._place_order(c["token"], rest["id"], "b-1", total=200.0, delivery_lat=28.6200, delivery_lng=77.2150).json()
        o2 = self._place_order(c["token"], rest["id"], "b-2", total=210.0, delivery_lat=28.6210, delivery_lng=77.2160).json()
        for oid, evt in [(o1["id"], "evt_b1"), (o2["id"], "evt_b2")]:
            self._pay_order(oid, 200.0 if oid == o1["id"] else 210.0, event_id=evt)
            self.client.post(f"/api/orders/{oid}/status", json.dumps({"status": "ACCEPTED"}), content_type="application/json", **_auth(rest["token"]))
            self.client.post(f"/api/orders/{oid}/status", json.dumps({"status": "READY"}), content_type="application/json", **_auth(rest["token"]))

        run_dispatch_cycle()
        off1 = DispatchOffer.objects.get(order_id=o1["id"], status=OfferStatus.PENDING)
        acc1 = self.client.post(f"/api/riders/{rider['id']}/offers/{off1.id}/accept", content_type="application/json", **_auth(rider["token"]))
        self.assertEqual(acc1.status_code, 200)

        # Now dispatch Order 2 -> rider has active_orders=1 < cap=2 and tiny detour -> batched offer!
        dispatch_single_order(o2["id"])
        off2 = DispatchOffer.objects.get(order_id=o2["id"], status=OfferStatus.PENDING)
        self.assertEqual(off2.rider_id, rider["id"])
        self.assertTrue(off2.is_batched)

        # Rate limiting check
        with override_settings(RATE_LIMIT_ORDERS_PER_MIN=2):
            clear_rate_limits()
            r_ok1 = self._place_order(c["token"], rest["id"], "rl-1", total=100.0)
            r_ok2 = self._place_order(c["token"], rest["id"], "rl-2", total=100.0)
            r_lim = self._place_order(c["token"], rest["id"], "rl-3", total=100.0)
            self.assertEqual(r_ok1.status_code, 201)
            self.assertEqual(r_ok2.status_code, 201)
            self.assertEqual(r_lim.status_code, 429)
            self.assertEqual(r_lim.json()["error"]["code"], "RATE_LIMITED")


@override_settings(
    ENABLE_EVAL_HOOKS=True,
    PAYMENT_WEBHOOK_SECRET="whsec_aiopen_r2_test",
    REDIS_URL="",
    RATE_LIMIT_ENABLED=False,
)
class TomatoConcurrencyRaceTests(TransactionTestCase):
    """G1: Multi-threaded integration tests proving zero double assignment & zero capacity overflow."""

    def setUp(self) -> None:
        _reset_ephemeral()
        self.client = Client()

    def _setup_ready_order(self, cust_token: str, rest_token: str, rest_id: str, key: str) -> str:
        o = self.client.post(
            "/api/orders",
            data=json.dumps({"restaurant_id": rest_id, "total": 300.0}),
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=key,
            **_auth(cust_token),
        ).json()
        oid = o["id"]
        raw = json.dumps(
            {"id": f"evt_{key}", "type": "payment.succeeded", "data": {"order_id": oid, "amount": 300.0}}
        ).encode("utf-8")
        self.client.post(
            "/api/payments/webhook",
            data=raw,
            content_type="application/json",
            HTTP_X_SIGNATURE=_sign_webhook(raw),
        )
        self.client.post(f"/api/orders/{oid}/status", json.dumps({"status": "ACCEPTED"}), content_type="application/json", **_auth(rest_token))
        self.client.post(f"/api/orders/{oid}/status", json.dumps({"status": "READY"}), content_type="application/json", **_auth(rest_token))
        return oid

    def test_parallel_accept_same_order_exactly_one_winner(self):
        actors = self.client.post(
            "/api/eval/actors",
            data=json.dumps({"riders": 5, "restaurants": 1, "customers": 1, "near": {"lat": 28.61, "lng": 77.20}, "rider_capacity": 2}),
            content_type="application/json",
        ).json()
        c = actors["customers"][0]
        rest = actors["restaurants"][0]
        r1 = actors["riders"][0]
        oid = self._setup_ready_order(c["token"], rest["token"], rest["id"], "race-same-1")
        run_dispatch_cycle()
        offer = DispatchOffer.objects.get(order_id=oid, status=OfferStatus.PENDING)

        from core.auth import TomatoPrincipal

        def _try_accept(_):
            principal = TomatoPrincipal(id=offer.rider_id, role="rider", capacity=2)
            try:
                accept_dispatch_offer(rider_id=offer.rider_id, offer_id=offer.id, principal=principal)
                return "won"
            except Exception:
                return "lost"

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(_try_accept, range(8)))

        self.assertEqual(results.count("won"), 1)
        self.assertEqual(OrderAssignment.objects.filter(order_id=oid).count(), 1)
        self.assertEqual(Actor.objects.get(id=offer.rider_id).active_orders_count, 1)

    def test_parallel_capacity_limit_never_exceeded(self):
        actors = self.client.post(
            "/api/eval/actors",
            data=json.dumps({"riders": 1, "restaurants": 1, "customers": 1, "near": {"lat": 28.61, "lng": 77.20}, "rider_capacity": 1}),
            content_type="application/json",
        ).json()
        c = actors["customers"][0]
        rest = actors["restaurants"][0]
        rider = actors["riders"][0]

        oid1 = self._setup_ready_order(c["token"], rest["token"], rest["id"], "cap-1")
        oid2 = self._setup_ready_order(c["token"], rest["token"], rest["id"], "cap-2")
        now = db_now()
        # Simulate 2 pending offers targeting the SAME rider (capacity=1) racing simultaneously.
        off1 = DispatchOffer.objects.create(
            id="off_cap_1", order_id=oid1, rider_id=rider["id"], status=OfferStatus.PENDING,
            fencing_token=0, created_at=now, expires_at=now + timedelta(seconds=30),
        )
        off2 = DispatchOffer.objects.create(
            id="off_cap_2", order_id=oid2, rider_id=rider["id"], status=OfferStatus.PENDING,
            fencing_token=0, created_at=now, expires_at=now + timedelta(seconds=30),
        )

        from core.auth import TomatoPrincipal

        def _accept_offer(offer_obj):
            principal = TomatoPrincipal(id=rider["id"], role="rider", capacity=1)
            try:
                accept_dispatch_offer(rider_id=rider["id"], offer_id=offer_obj.id, principal=principal)
                return "won"
            except Exception:
                return "lost"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(_accept_offer, [off1, off2]))

        self.assertEqual(results.count("won"), 1)
        self.assertEqual(results.count("lost"), 1)
        self.assertEqual(Actor.objects.get(id=rider["id"]).active_orders_count, 1)
        self.assertEqual(OrderAssignment.objects.filter(rider_id=rider["id"]).count(), 1)

    def test_concurrent_idempotent_order_creation_creates_exactly_one(self):
        actors = self.client.post(
            "/api/eval/actors",
            data=json.dumps({"riders": 1, "restaurants": 1, "customers": 1, "near": {"lat": 28.61, "lng": 77.20}}),
            content_type="application/json",
        ).json()
        c = actors["customers"][0]
        rest = actors["restaurants"][0]

        from core.auth import TomatoPrincipal
        from delivery.serializers import CreateOrderRequestSerializer
        from delivery.services import create_order_idempotent
        from django.db import connections

        def _create(_):
            try:
                ser = CreateOrderRequestSerializer(data={"restaurant_id": rest["id"], "total": 199.0})
                ser.is_valid(raise_exception=True)
                principal = TomatoPrincipal(id=c["id"], role="customer")
                order, _ = create_order_idempotent(
                    principal=principal,
                    idempotency_key="concurrent-idem-key",
                    validated_data=ser.validated_data,
                )
                return str(order.id)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(pool.map(_create, range(8)))

        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(Order.objects.count(), 1)

    def test_m5_sse_tracking_stream_receives_snapshot_and_location_eta(self):
        actors = self.client.post(
            "/api/eval/actors",
            data=json.dumps({"riders": 1, "restaurants": 1, "customers": 1, "near": {"lat": 28.6139, "lng": 77.2090}, "rider_capacity": 2}),
            content_type="application/json",
        ).json()
        c = actors["customers"][0]
        rest = actors["restaurants"][0]
        rider = actors["riders"][0]

        oid = self._setup_ready_order(c["token"], rest["token"], rest["id"], "sse-1")
        run_dispatch_cycle()
        off = DispatchOffer.objects.get(order_id=oid, status=OfferStatus.PENDING)
        self.client.post(f"/api/riders/{rider['id']}/offers/{off.id}/accept", content_type="application/json", **_auth(rider["token"]))

        async def _consume():
            ac = AsyncClient()
            resp = await ac.get(f"/api/orders/{oid}/track?token={c['token']}")
            assert resp.status_code == 200, f"SSE status={resp.status_code} body={resp.content!r}"
            assert "text/event-stream" in resp["Content-Type"]
            aiter = resp.streaming_content.__aiter__()
            first = await aiter.__anext__()
            # Trigger a live GPS ping while stream is open
            await asyncio.to_thread(
                self.client.post,
                f"/api/riders/{rider['id']}/location",
                json.dumps({"lat": 28.6160, "lng": 77.2110}),
                content_type="application/json",
                **_auth(rider["token"]),
            )
            second = await asyncio.wait_for(aiter.__anext__(), timeout=3.0)
            await aiter.aclose()
            return first.decode("utf-8"), second.decode("utf-8")

        first_evt, second_evt = asyncio.run(_consume())
        self.assertIn("event: snapshot", first_evt)
        self.assertIn("event: location", second_evt)
        self.assertIn("eta_seconds", second_evt)
        # Ensure subscriber was cleaned up cleanly (zero memory leak!)
        self.assertEqual(hub.active_subscribers(oid), 0)
