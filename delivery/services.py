from __future__ import annotations

import hashlib
import hmac
import json
import logging
import math
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from core.auth import TomatoPrincipal
from core.exceptions import TomatoAPIError
from core.geo import calculate_order_eta_seconds
from core.location_store import get_rider_location
from core.queue import wake_dispatch_worker
from core.realtime import TERMINAL_STATUSES, publish_order_event
from delivery.models import (
    Actor,
    ActorRole,
    DispatchOffer,
    OfferStatus,
    Order,
    OrderAssignment,
    OrderStatus,
    OrderStatusHistory,
    OutboxEvent,
    PaymentStatus,
    WebhookEvent,
)
from delivery.state_machine import (
    allowed_roles_for_transition,
    is_transition_allowed,
)

logger = logging.getLogger(__name__)

# SQLite does not support row-level SELECT FOR UPDATE locking across threads.
# This process mutex guards critical write sections ONLY when running on SQLite dev/tests.
# On PostgreSQL, real row locks (FOR UPDATE / SKIP LOCKED) + unique constraints handle concurrency.
_SQLITE_TX_LOCK = threading.RLock()


@contextmanager
def concurrency_guard():
    if connection.vendor == "sqlite":
        with _SQLITE_TX_LOCK:
            yield
    else:
        yield


def db_now() -> datetime:
    """Single source of truth for wall-clock timestamps.
    Uses PostgreSQL NOW() on Postgres to eliminate container clock skew."""
    if connection.vendor == "postgresql":
        with connection.cursor() as cur:
            cur.execute("SELECT NOW()")
            row = cur.fetchone()
            if row and row[0] is not None:
                dt = row[0]
                if dt.tzinfo is None:
                    return dt.replace(tzinfo=dt_timezone.utc)
                return dt
    return timezone.now()


def _canonical_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def can_view_order(order: Order, principal: TomatoPrincipal) -> bool:
    if principal.role == ActorRole.ADMIN:
        return True
    if principal.role == ActorRole.CUSTOMER:
        return order.customer_id == principal.id
    if principal.role == ActorRole.RESTAURANT:
        return order.restaurant_id == principal.id
    if principal.role == ActorRole.RIDER:
        if order.assigned_rider_id == principal.id:
            return True
        return DispatchOffer.objects.filter(
            order_id=order.id,
            rider_id=principal.id,
            status=OfferStatus.PENDING,
        ).exists()
    return False


def compute_delay_reason_summary(order: Order, now: datetime | None = None) -> tuple[str, bool, int]:
    """Deterministic, auditable delay classifier for order JSON & AI Support ops labels."""
    ref = now or db_now()
    if order.status == OrderStatus.CANCELLED:
        return ("CANCELLED", False, 0)
    if order.status == OrderStatus.DELIVERED:
        elapsed = int(max(0, ((order.delivered_at or ref) - order.created_at).total_seconds()))
        return ("DELIVERED", False, elapsed)

    elapsed = int(max(0, (ref - order.created_at).total_seconds()))

    if order.status == OrderStatus.PLACED:
        if order.payment_status == PaymentStatus.PENDING:
            return ("PAYMENT_PENDING", elapsed > 300, elapsed)
        if order.payment_status == PaymentStatus.FAILED:
            return ("PAYMENT_FAILED", True, elapsed)
        since_paid = (ref - (order.paid_at or order.created_at)).total_seconds()
        if since_paid > 180:
            return ("RESTAURANT_ACCEPT_DELAY", True, elapsed)
        return ("ON_TIME", False, elapsed)

    if order.status == OrderStatus.ACCEPTED:
        since_accept = (ref - (order.accepted_at or order.created_at)).total_seconds()
        if since_accept > 900:
            return ("RESTAURANT_PREP_DELAY", True, elapsed)
        return ("ON_TIME", False, elapsed)

    if order.status == OrderStatus.READY:
        if order.assigned_rider_id:
            rider_loc = get_rider_location(order.assigned_rider_id, now_ts=ref.timestamp())
            if rider_loc is not None and not rider_loc.is_online:
                return ("RIDER_OFFLINE", True, elapsed)
            since_assign = (ref - (order.assigned_at or order.ready_at or order.created_at)).total_seconds()
            if since_assign > 300:
                return ("PICKUP_DELAY", True, elapsed)
            return ("ON_TIME", False, elapsed)

        expired_count = DispatchOffer.objects.filter(
            order_id=order.id,
            status__in=[OfferStatus.EXPIRED, OfferStatus.REJECTED],
        ).count()
        since_ready = (ref - (order.ready_at or order.created_at)).total_seconds()
        if order.dispatch_exhausted:
            return ("NO_RIDER_AVAILABLE", True, elapsed)
        if expired_count >= 2:
            return ("OFFER_TIMEOUT_CHURN", since_ready > 60, elapsed)
        if since_ready > 90:
            return ("NO_RIDER_AVAILABLE", True, elapsed)
        return ("ON_TIME", False, elapsed)

    if order.status == OrderStatus.PICKED_UP:
        if order.assigned_rider_id:
            rider_loc = get_rider_location(order.assigned_rider_id, now_ts=ref.timestamp())
            if rider_loc is not None and not rider_loc.is_online:
                return ("RIDER_OFFLINE", True, elapsed)
        since_pickup = (ref - (order.picked_up_at or order.created_at)).total_seconds()
        if since_pickup > 1800:
            return ("DELIVERY_IN_TRANSIT_DELAY", True, elapsed)
        return ("ON_TIME", False, elapsed)

    return ("ON_TIME", False, elapsed)


def serialize_order(order: Order, now: datetime | None = None) -> dict[str, Any]:
    ref = now or db_now()
    rider_loc_dict: dict[str, Any] | None = None
    rlat: float | None = None
    rlng: float | None = None
    if order.assigned_rider_id:
        loc = get_rider_location(order.assigned_rider_id, now_ts=ref.timestamp())
        if loc is not None:
            rlat, rlng = loc.lat, loc.lng
            rider_loc_dict = {
                "lat": loc.lat,
                "lng": loc.lng,
                "is_online": loc.is_online,
                "last_seen_ts": loc.ts,
            }

    eta_seconds = calculate_order_eta_seconds(
        status=order.status,
        pickup_lat=order.pickup_lat,
        pickup_lng=order.pickup_lng,
        delivery_lat=order.delivery_lat,
        delivery_lng=order.delivery_lng,
        rider_lat=rlat,
        rider_lng=rlng,
    )
    delay_reason, is_late, elapsed_s = compute_delay_reason_summary(order, now=ref)

    return {
        "id": str(order.id),
        "status": order.status,
        "total": float(order.total),
        "currency": order.currency,
        "payment_status": order.payment_status,
        "customer_id": order.customer_id,
        "restaurant_id": order.restaurant_id,
        "assigned_rider_id": order.assigned_rider_id,
        "items": order.items,
        "pickup": {"lat": order.pickup_lat, "lng": order.pickup_lng},
        "delivery": {"lat": order.delivery_lat, "lng": order.delivery_lng},
        "rider_location": rider_loc_dict,
        "eta_seconds": eta_seconds,
        "eta_minutes": round(eta_seconds / 60.0, 1) if eta_seconds is not None else None,
        "delay_reason": delay_reason,
        "is_late": is_late,
        "elapsed_seconds": elapsed_s,
        "fencing_token": order.fencing_token,
        "version": order.version,
        "cancel_reason": order.cancel_reason,
        "timestamps": {
            "created_at": order.created_at.isoformat() if order.created_at else None,
            "paid_at": order.paid_at.isoformat() if order.paid_at else None,
            "accepted_at": order.accepted_at.isoformat() if order.accepted_at else None,
            "ready_at": order.ready_at.isoformat() if order.ready_at else None,
            "assigned_at": order.assigned_at.isoformat() if order.assigned_at else None,
            "picked_up_at": order.picked_up_at.isoformat() if order.picked_up_at else None,
            "delivered_at": order.delivered_at.isoformat() if order.delivered_at else None,
            "cancelled_at": order.cancelled_at.isoformat() if order.cancelled_at else None,
        },
        "created_at": order.created_at.isoformat() if order.created_at else None,
        "updated_at": order.updated_at.isoformat() if order.updated_at else None,
    }


def create_order_idempotent(
    *,
    principal: TomatoPrincipal,
    idempotency_key: str,
    validated_data: dict[str, Any],
) -> tuple[Order, bool]:
    """Creates an order idempotently using (customer_id, idempotency_key) UNIQUE constraint
    + SHA-256 request body hash conflict detection."""
    key = (idempotency_key or "").strip()
    if not key:
        raise TomatoAPIError(
            code="MISSING_IDEMPOTENCY_KEY",
            message="Header 'Idempotency-Key' is required.",
            http_status=400,
        )
    if len(key) > 128:
        raise TomatoAPIError(
            code="INVALID_IDEMPOTENCY_KEY",
            message="Header 'Idempotency-Key' must be at most 128 characters.",
            http_status=400,
        )

    customer_id = principal.id
    if principal.role == ActorRole.ADMIN and validated_data.get("customer_id"):
        customer_id = str(validated_data["customer_id"])

    customer = Actor.objects.filter(id=customer_id, role=ActorRole.CUSTOMER, is_active=True).first()
    if customer is None:
        raise TomatoAPIError(
            code="CUSTOMER_NOT_FOUND",
            message=f"Active customer '{customer_id}' not found.",
            http_status=404,
        )

    restaurant_id = str(validated_data["restaurant_id"])
    restaurant = Actor.objects.filter(id=restaurant_id, role=ActorRole.RESTAURANT, is_active=True).first()
    if restaurant is None:
        raise TomatoAPIError(
            code="RESTAURANT_NOT_FOUND",
            message=f"Active restaurant '{restaurant_id}' not found.",
            http_status=404,
        )

    # Resolve pickup coordinates
    if validated_data.get("pickup"):
        pickup_lat = float(validated_data["pickup"]["lat"])
        pickup_lng = float(validated_data["pickup"]["lng"])
    elif validated_data.get("pickup_lat") is not None:
        pickup_lat = float(validated_data["pickup_lat"])
        pickup_lng = float(validated_data["pickup_lng"])
    elif restaurant.lat is not None and restaurant.lng is not None:
        pickup_lat = float(restaurant.lat)
        pickup_lng = float(restaurant.lng)
    else:
        raise TomatoAPIError(
            code="MISSING_PICKUP_LOCATION",
            message="Restaurant has no default coordinates; provide pickup_lat/pickup_lng.",
            http_status=400,
        )

    # Resolve delivery coordinates
    if validated_data.get("dropoff"):
        delivery_lat = float(validated_data["dropoff"]["lat"])
        delivery_lng = float(validated_data["dropoff"]["lng"])
    elif validated_data.get("delivery_location"):
        delivery_lat = float(validated_data["delivery_location"]["lat"])
        delivery_lng = float(validated_data["delivery_location"]["lng"])
    elif validated_data.get("delivery_lat") is not None:
        delivery_lat = float(validated_data["delivery_lat"])
        delivery_lng = float(validated_data["delivery_lng"])
    elif customer.lat is not None and customer.lng is not None:
        delivery_lat = float(customer.lat)
        delivery_lng = float(customer.lng)
    else:
        # Fallback slightly offset from restaurant if customer had no coordinates
        delivery_lat = pickup_lat + 0.01
        delivery_lng = pickup_lng + 0.01

    total: Decimal = validated_data["resolved_total"]
    items = validated_data["normalized_items"]
    currency = str(validated_data.get("currency", "INR")).upper()[:8]
    notes = str(validated_data.get("notes", ""))[:500]

    req_hash = _canonical_hash(
        {
            "customer_id": customer_id,
            "restaurant_id": restaurant_id,
            "items": items,
            "total": str(total),
            "currency": currency,
            "pickup_lat": round(pickup_lat, 6),
            "pickup_lng": round(pickup_lng, 6),
            "delivery_lat": round(delivery_lat, 6),
            "delivery_lng": round(delivery_lng, 6),
            "notes": notes,
        }
    )

    try:
        with concurrency_guard():
            existing = Order.objects.filter(customer_id=customer_id, idempotency_key=key).first()
            if existing is not None:
                if existing.request_hash != req_hash:
                    raise TomatoAPIError(
                        code="IDEMPOTENCY_KEY_CONFLICT",
                        message="Idempotency-Key was already used with a different request payload.",
                        http_status=409,
                    )
                return (existing, True)

            with transaction.atomic():
                order = Order.objects.create(
                    id=f"ord_{uuid.uuid4().hex[:16]}",
                    customer=customer,
                    restaurant=restaurant,
                    idempotency_key=key,
                    request_hash=req_hash,
                    status=OrderStatus.PLACED,
                    payment_status=PaymentStatus.PENDING,
                    items=items,
                    total=total,
                    currency=currency,
                    pickup_lat=pickup_lat,
                    pickup_lng=pickup_lng,
                    delivery_lat=delivery_lat,
                    delivery_lng=delivery_lng,
                    dispatch_radius_km=float(settings.DISPATCH_INITIAL_RADIUS_KM),
                    notes=notes,
                )
                OrderStatusHistory.objects.create(
                    order=order,
                    from_status="",
                    to_status=OrderStatus.PLACED,
                    actor_id=principal.id,
                    actor_role=principal.role,
                    reason="Order placed",
                )
        return (order, False)
    except IntegrityError:
        with concurrency_guard():
            existing = Order.objects.filter(customer_id=customer_id, idempotency_key=key).first()
        if existing is not None:
            if existing.request_hash != req_hash:
                raise TomatoAPIError(
                    code="IDEMPOTENCY_KEY_CONFLICT",
                    message="Idempotency-Key was already used with a different request payload.",
                    http_status=409,
                )
            return (existing, True)
        raise


def transition_order_status(
    *,
    order_id: str,
    target_status: str,
    principal: TomatoPrincipal,
    reason: str = "",
) -> Order:
    """Strictly validates state transitions, payment gate, ownership, and writes Outbox atomically."""
    now = db_now()
    should_wake_worker = False
    event_payload: dict[str, Any] | None = None
    is_terminal = False

    with concurrency_guard():
        with transaction.atomic():
            order_qs = Order.objects.select_for_update() if connection.vendor == "postgresql" else Order.objects
            order = order_qs.filter(id=order_id).first()
            if order is None:
                raise TomatoAPIError(
                    code="ORDER_NOT_FOUND",
                    message=f"Order '{order_id}' not found.",
                    http_status=404,
                )

            if not can_view_order(order, principal):
                raise TomatoAPIError(
                    code="FORBIDDEN",
                    message="You do not have permission to modify this order.",
                    http_status=403,
                )

            current_status = order.status
            if not is_transition_allowed(current_status, target_status):
                raise TomatoAPIError(
                    code="INVALID_STATE_TRANSITION",
                    message=f"Cannot transition order from {current_status} to {target_status}.",
                    http_status=409,
                    details={"from": current_status, "to": target_status},
                )

            allowed_roles = allowed_roles_for_transition(current_status, target_status)
            if principal.role not in allowed_roles:
                raise TomatoAPIError(
                    code="FORBIDDEN_TRANSITION",
                    message=f"Role '{principal.role}' cannot transition order from {current_status} to {target_status}.",
                    http_status=403,
                    details={"allowed_roles": sorted(allowed_roles)},
                )

            # Fine-grained ownership checks
            if target_status in {OrderStatus.ACCEPTED, OrderStatus.READY} and principal.role == ActorRole.RESTAURANT:
                if order.restaurant_id != principal.id:
                    raise TomatoAPIError(
                        code="FORBIDDEN",
                        message="Only the owning restaurant can update this order.",
                        http_status=403,
                    )

            if target_status in {OrderStatus.PICKED_UP, OrderStatus.DELIVERED} and principal.role == ActorRole.RIDER:
                if order.assigned_rider_id != principal.id:
                    raise TomatoAPIError(
                        code="FORBIDDEN",
                        message="Only the assigned rider can pick up or deliver this order.",
                        http_status=403,
                    )

            if target_status in {OrderStatus.PICKED_UP, OrderStatus.DELIVERED} and not order.assigned_rider_id:
                raise TomatoAPIError(
                    code="NO_RIDER_ASSIGNED",
                    message=f"Cannot mark order {target_status} without an assigned rider.",
                    http_status=409,
                )

            # Payment gate (M6): order CANNOT move to ACCEPTED until payment succeeded.
            if target_status == OrderStatus.ACCEPTED and order.payment_status != PaymentStatus.SUCCEEDED:
                raise TomatoAPIError(
                    code="PAYMENT_REQUIRED",
                    message="Order cannot be accepted until payment succeeds.",
                    http_status=409,
                    details={"payment_status": order.payment_status},
                )

            # Apply state update
            order.status = target_status
            order.version += 1

            if target_status == OrderStatus.ACCEPTED:
                order.accepted_at = now
            elif target_status == OrderStatus.READY:
                order.ready_at = now
                order.dispatch_next_attempt_at = now
                order.dispatch_exhausted = False
                order.dispatch_radius_km = float(settings.DISPATCH_INITIAL_RADIUS_KM)
                # Transactional Outbox write: commits ATOMICALLY with status=READY!
                OutboxEvent.objects.get_or_create(
                    dedupe_key=f"order_ready:{order.id}:{order.version}",
                    defaults={
                        "event_type": "ORDER_READY_FOR_DISPATCH",
                        "order": order,
                        "payload": {"order_id": str(order.id)},
                    },
                )
                should_wake_worker = True
            elif target_status == OrderStatus.PICKED_UP:
                order.picked_up_at = now
            elif target_status == OrderStatus.DELIVERED:
                order.delivered_at = now
                is_terminal = True
                if order.assigned_rider_id:
                    rider_qs = Actor.objects.select_for_update() if connection.vendor == "postgresql" else Actor.objects
                    rider = rider_qs.filter(id=order.assigned_rider_id).first()
                    if rider and rider.active_orders_count > 0:
                        rider.active_orders_count -= 1
                        rider.save(update_fields=["active_orders_count", "updated_at"])
                    OrderAssignment.objects.filter(order_id=order.id, released_at__isnull=True).update(
                        released_at=now
                    )
            elif target_status == OrderStatus.CANCELLED:
                order.cancelled_at = now
                order.cancel_reason = reason[:255]
                order.cancelled_by_role = principal.role
                is_terminal = True
                if order.payment_status == PaymentStatus.SUCCEEDED:
                    order.payment_status = PaymentStatus.REFUND_REQUIRED
                # Immediately cancel any pending offers so a rider can never accept a cancelled order.
                DispatchOffer.objects.filter(order_id=order.id, status=OfferStatus.PENDING).update(
                    status=OfferStatus.CANCELLED,
                    responded_at=now,
                )
                # Free assigned rider's capacity if cancelled before pickup.
                if order.assigned_rider_id:
                    rider_qs = Actor.objects.select_for_update() if connection.vendor == "postgresql" else Actor.objects
                    rider = rider_qs.filter(id=order.assigned_rider_id).first()
                    if rider and rider.active_orders_count > 0:
                        rider.active_orders_count -= 1
                        rider.save(update_fields=["active_orders_count", "updated_at"])
                    OrderAssignment.objects.filter(order_id=order.id, released_at__isnull=True).update(
                        released_at=now
                    )

            order.save()

            OrderStatusHistory.objects.create(
                order=order,
                from_status=current_status,
                to_status=target_status,
                actor_id=principal.id,
                actor_role=principal.role,
                reason=reason[:255],
            )
            event_payload = serialize_order(order, now=now)

    if should_wake_worker:
        wake_dispatch_worker()

    if event_payload is not None:
        publish_order_event(
            order_id=str(order.id),
            event_type="status",
            data=event_payload,
            terminal=is_terminal,
        )

    return order


def verify_webhook_signature(raw_body: bytes, signature_header: str | None) -> int:
    """Verifies X-Signature: t=<unix>,v1=<hex HMAC-SHA256(secret, '<t>.<raw_body>')>.
    Uses constant-time comparison and enforces replay-attack timestamp window."""
    if not signature_header or not signature_header.strip():
        raise TomatoAPIError(
            code="INVALID_SIGNATURE",
            message="Missing X-Signature header.",
            http_status=401,
        )

    parts: dict[str, str] = {}
    for segment in signature_header.split(","):
        if "=" not in segment:
            continue
        k, v = segment.split("=", 1)
        parts[k.strip()] = v.strip()

    ts_raw = parts.get("t", "")
    sig_hex = parts.get("v1", "")
    if not ts_raw or not sig_hex:
        raise TomatoAPIError(
            code="INVALID_SIGNATURE",
            message="X-Signature header must include 't' and 'v1' fields.",
            http_status=401,
        )

    try:
        ts_val = int(ts_raw)
    except ValueError as exc:
        raise TomatoAPIError(
            code="INVALID_SIGNATURE",
            message="X-Signature timestamp 't' must be an integer Unix timestamp.",
            http_status=401,
        ) from exc

    tolerance = int(settings.PAYMENT_WEBHOOK_TOLERANCE_SECONDS)
    now_ts = int(time.time())
    if abs(now_ts - ts_val) > tolerance:
        raise TomatoAPIError(
            code="WEBHOOK_REPLAY_EXPIRED",
            message="Webhook timestamp is outside the allowed replay tolerance window.",
            http_status=401,
            details={"tolerance_seconds": tolerance},
        )

    secret = str(settings.PAYMENT_WEBHOOK_SECRET).encode("utf-8")
    signed_payload = f"{ts_raw}.".encode("utf-8") + raw_body
    expected_hex = hmac.new(secret, signed_payload, hashlib.sha256).hexdigest()

    if not hmac.compare_digest(expected_hex, sig_hex.lower()):
        raise TomatoAPIError(
            code="INVALID_SIGNATURE",
            message="Webhook HMAC signature verification failed.",
            http_status=401,
        )

    return ts_val


def process_payment_webhook(*, raw_body: bytes, signature_header: str | None) -> tuple[dict[str, Any], int]:
    """Verifies signature, prevents replays, checks exact amount, and processes idempotently."""
    ts_val = verify_webhook_signature(raw_body, signature_header)

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TomatoAPIError(
            code="INVALID_JSON",
            message="Webhook body must be valid UTF-8 JSON.",
            http_status=400,
        ) from exc

    if not isinstance(payload, dict):
        raise TomatoAPIError(
            code="VALIDATION_ERROR",
            message="Webhook payload must be a JSON object.",
            http_status=400,
        )

    event_id = str(payload.get("id", "")).strip()
    event_type = str(payload.get("type", "")).strip()
    data = payload.get("data")
    if not event_id or not event_type or not isinstance(data, dict):
        raise TomatoAPIError(
            code="VALIDATION_ERROR",
            message="Webhook payload requires 'id', 'type', and object 'data'.",
            http_status=400,
        )

    order_id = str(data.get("order_id", "")).strip()
    if not order_id:
        raise TomatoAPIError(
            code="VALIDATION_ERROR",
            message="Webhook 'data.order_id' is required.",
            http_status=400,
        )

    # Fast idempotency check
    existing_evt = WebhookEvent.objects.filter(event_id=event_id).first()
    if existing_evt is not None:
        return (
            {"status": "duplicate", "processed": False, "event_id": event_id, "outcome": existing_evt.outcome},
            200,
        )

    now = db_now()
    rt_payload: dict[str, Any] | None = None
    outcome = "ignored"

    try:
        with concurrency_guard():
            with transaction.atomic():
                if WebhookEvent.objects.filter(event_id=event_id).exists():
                    return (
                        {"status": "duplicate", "processed": False, "event_id": event_id},
                        200,
                    )

                order_qs = Order.objects.select_for_update() if connection.vendor == "postgresql" else Order.objects
                order = order_qs.filter(id=order_id).first()
                if order is None:
                    raise TomatoAPIError(
                        code="ORDER_NOT_FOUND",
                        message=f"Order '{order_id}' referenced by webhook not found.",
                        http_status=404,
                    )

                if event_type == "payment.succeeded":
                    raw_amount = data.get("amount")
                    if raw_amount is None or isinstance(raw_amount, bool):
                        raise TomatoAPIError(
                            code="VALIDATION_ERROR",
                            message="Webhook 'data.amount' is required for payment.succeeded.",
                            http_status=400,
                        )
                    try:
                        amount_f = float(raw_amount)
                        if not math.isfinite(amount_f):
                            raise ValueError("non-finite")
                        paid_amount = Decimal(str(raw_amount)).quantize(Decimal("0.01"))
                    except (InvalidOperation, ValueError) as exc:
                        raise TomatoAPIError(
                            code="VALIDATION_ERROR",
                            message="Webhook 'data.amount' must be a valid finite number.",
                            http_status=400,
                        ) from exc

                    if paid_amount != order.total.quantize(Decimal("0.01")):
                        raise TomatoAPIError(
                            code="PAYMENT_AMOUNT_MISMATCH",
                            message="Webhook payment amount does not match order total.",
                            http_status=400,
                            details={
                                "expected": float(order.total),
                                "received": float(paid_amount),
                            },
                        )

                    if order.status == OrderStatus.CANCELLED:
                        # Edge case: late payment arrives after cancellation -> flag for refund!
                        order.payment_status = PaymentStatus.REFUND_REQUIRED
                        order.payment_event_id = event_id
                        order.paid_at = now
                        order.save(update_fields=["payment_status", "payment_event_id", "paid_at", "updated_at"])
                        outcome = "refund_required_order_cancelled"
                    elif order.payment_status == PaymentStatus.SUCCEEDED:
                        outcome = "already_paid"
                    else:
                        order.payment_status = PaymentStatus.SUCCEEDED
                        order.payment_event_id = event_id
                        order.paid_at = now
                        order.version += 1
                        order.save(
                            update_fields=["payment_status", "payment_event_id", "paid_at", "version", "updated_at"]
                        )
                        outcome = "payment_succeeded"
                        rt_payload = serialize_order(order, now=now)

                elif event_type == "payment.failed":
                    # Never downgrade an already-succeeded payment from an out-of-order failure webhook.
                    if order.payment_status != PaymentStatus.SUCCEEDED:
                        order.payment_status = PaymentStatus.FAILED
                        order.save(update_fields=["payment_status", "updated_at"])
                        outcome = "payment_failed"
                        rt_payload = serialize_order(order, now=now)
                    else:
                        outcome = "ignored_already_paid"
                else:
                    outcome = f"ignored_event_type:{event_type}"

                WebhookEvent.objects.create(
                    event_id=event_id,
                    event_type=event_type,
                    order=order,
                    payload=payload,
                    outcome=outcome,
                    signature_timestamp=ts_val,
                )
    except IntegrityError:
        return ({"status": "duplicate", "processed": False, "event_id": event_id}, 200)

    if rt_payload is not None:
        publish_order_event(
            order_id=order_id,
            event_type="payment",
            data=rt_payload,
            terminal=False,
        )

    return (
        {"status": "ok", "processed": True, "event_id": event_id, "outcome": outcome},
        200,
    )


def accept_dispatch_offer(*, rider_id: str, offer_id: str, principal: TomatoPrincipal) -> dict[str, Any]:
    """Concurrency-safe atomic offer accept.
    Lock ordering: Rider -> Order -> Offer (prevents deadlocks under parallel load).
    Guarantees:
      1. Zero double assignment (FOR UPDATE + assigned_rider IS NULL + OneToOne OrderAssignment).
      2. Zero capacity overflow (active_orders_count < capacity checked inside lock).
      3. Zero late accepts (expires_at > db_now checked atomically).
      4. Zero ghost-worker overwrites (fencing_token match)."""
    if principal.role == ActorRole.RIDER and principal.id != rider_id:
        raise TomatoAPIError(
            code="FORBIDDEN",
            message="Riders can only accept their own offers.",
            http_status=403,
        )

    now = db_now()
    requeue_order_ids: list[str] = []
    rt_payload: dict[str, Any] | None = None
    assigned_order_id = ""

    with concurrency_guard():
        with transaction.atomic():
            # Pre-read offer IDs without lock to determine lock order keys.
            offer_ref = DispatchOffer.objects.filter(id=offer_id).values("id", "order_id", "rider_id").first()
            if offer_ref is None:
                raise TomatoAPIError(
                    code="OFFER_NOT_FOUND",
                    message=f"Offer '{offer_id}' not found.",
                    http_status=404,
                )
            if offer_ref["rider_id"] != rider_id:
                raise TomatoAPIError(
                    code="FORBIDDEN",
                    message="Offer does not belong to this rider.",
                    http_status=403,
                )

            use_lock = connection.vendor == "postgresql"
            rider_qs = Actor.objects.select_for_update() if use_lock else Actor.objects
            order_qs = Order.objects.select_for_update() if use_lock else Order.objects
            offer_qs = DispatchOffer.objects.select_for_update() if use_lock else DispatchOffer.objects

            # Deterministic lock acquisition: Rider -> Order -> Offer
            rider = rider_qs.filter(id=rider_id, role=ActorRole.RIDER).first()
            if rider is None:
                raise TomatoAPIError(
                    code="RIDER_NOT_FOUND",
                    message=f"Rider '{rider_id}' not found.",
                    http_status=404,
                )

            order = order_qs.filter(id=offer_ref["order_id"]).first()
            if order is None:
                raise TomatoAPIError(
                    code="ORDER_NOT_FOUND",
                    message="Order for offer not found.",
                    http_status=404,
                )

            offer = offer_qs.filter(id=offer_id).first()
            if offer is None:
                raise TomatoAPIError(
                    code="OFFER_NOT_FOUND",
                    message=f"Offer '{offer_id}' not found.",
                    http_status=404,
                )

            if offer.status != OfferStatus.PENDING:
                raise TomatoAPIError(
                    code="OFFER_NOT_PENDING",
                    message=f"Offer is no longer pending (current status: {offer.status}).",
                    http_status=409,
                    details={"offer_status": offer.status},
                )

            # Enforce 30-second offer expiry at DB write time — beats any worker lag!
            if offer.expires_at <= now:
                offer.status = OfferStatus.EXPIRED
                offer.responded_at = now
                offer.save(update_fields=["status", "responded_at"])
                # Make sure order gets retried right away
                order.dispatch_next_attempt_at = now
                order.save(update_fields=["dispatch_next_attempt_at", "updated_at"])
                requeue_order_ids.append(str(order.id))
                raise TomatoAPIError(
                    code="OFFER_EXPIRED",
                    message="Offer has expired and can no longer be accepted.",
                    http_status=409,
                    details={"expired_at": offer.expires_at.isoformat()},
                )

            if order.status != OrderStatus.READY:
                offer.status = OfferStatus.CANCELLED
                offer.responded_at = now
                offer.save(update_fields=["status", "responded_at"])
                raise TomatoAPIError(
                    code="ORDER_NOT_READY",
                    message=f"Order is no longer READY (current status: {order.status}).",
                    http_status=409,
                )

            if order.assigned_rider_id is not None:
                offer.status = OfferStatus.CANCELLED
                offer.responded_at = now
                offer.save(update_fields=["status", "responded_at"])
                raise TomatoAPIError(
                    code="ORDER_ALREADY_ASSIGNED",
                    message="Order has already been assigned to another rider.",
                    http_status=409,
                )

            if offer.fencing_token < order.fencing_token:
                offer.status = OfferStatus.EXPIRED
                offer.responded_at = now
                offer.save(update_fields=["status", "responded_at"])
                raise TomatoAPIError(
                    code="STALE_OFFER_TOKEN",
                    message="Offer superseded by a newer dispatch round.",
                    http_status=409,
                )

            if rider.active_orders_count >= rider.capacity:
                raise TomatoAPIError(
                    code="RIDER_AT_CAPACITY",
                    message="Rider has already reached maximum active order capacity.",
                    http_status=409,
                    details={
                        "active_orders": rider.active_orders_count,
                        "capacity": rider.capacity,
                    },
                )

            # Hard uniqueness guard via OneToOne OrderAssignment
            try:
                OrderAssignment.objects.create(
                    order=order,
                    rider=rider,
                    offer_id=str(offer.id),
                    fencing_token=offer.fencing_token,
                    detour_km=offer.detour_km,
                    assigned_at=now,
                )
            except IntegrityError as exc:
                raise TomatoAPIError(
                    code="ORDER_ALREADY_ASSIGNED",
                    message="Order was concurrently assigned to another rider.",
                    http_status=409,
                ) from exc

            offer.status = OfferStatus.ACCEPTED
            offer.responded_at = now
            offer.save(update_fields=["status", "responded_at"])

            # Cancel any sibling pending offers for this order (defense in depth).
            DispatchOffer.objects.filter(order_id=order.id, status=OfferStatus.PENDING).exclude(id=offer.id).update(
                status=OfferStatus.CANCELLED,
                responded_at=now,
            )

            order.assigned_rider = rider
            order.assigned_at = now
            order.dispatch_next_attempt_at = None
            order.dispatch_exhausted = False
            order.version += 1
            order.save(
                update_fields=[
                    "assigned_rider",
                    "assigned_at",
                    "dispatch_next_attempt_at",
                    "dispatch_exhausted",
                    "version",
                    "updated_at",
                ]
            )

            rider.active_orders_count += 1
            rider.save(update_fields=["active_orders_count", "updated_at"])

            # If rider just hit capacity, cancel any other pending offers they held and re-dispatch those orders.
            if rider.active_orders_count >= rider.capacity:
                overflow_offers = list(
                    DispatchOffer.objects.filter(rider_id=rider.id, status=OfferStatus.PENDING)
                )
                for ov in overflow_offers:
                    ov.status = OfferStatus.CANCELLED
                    ov.responded_at = now
                    ov.save(update_fields=["status", "responded_at"])
                    requeue_order_ids.append(str(ov.order_id))
                if requeue_order_ids:
                    Order.objects.filter(id__in=requeue_order_ids, assigned_rider__isnull=True).update(
                        dispatch_next_attempt_at=now
                    )

            assigned_order_id = str(order.id)
            rt_payload = serialize_order(order, now=now)

    if requeue_order_ids:
        wake_dispatch_worker()

    if rt_payload is not None:
        publish_order_event(
            order_id=assigned_order_id,
            event_type="rider_assigned",
            data=rt_payload,
            terminal=False,
        )

    return {
        "offer_id": str(offer_id),
        "order_id": assigned_order_id,
        "rider_id": str(rider_id),
        "status": "ACCEPTED",
        "order": rt_payload,
    }


def reject_dispatch_offer(*, rider_id: str, offer_id: str, principal: TomatoPrincipal) -> dict[str, Any]:
    """Explicitly decline an offer and immediately wake dispatch to try the next rider."""
    if principal.role == ActorRole.RIDER and principal.id != rider_id:
        raise TomatoAPIError(
            code="FORBIDDEN",
            message="Riders can only reject their own offers.",
            http_status=403,
        )
    now = db_now()
    with concurrency_guard():
        with transaction.atomic():
            offer_qs = DispatchOffer.objects.select_for_update() if connection.vendor == "postgresql" else DispatchOffer.objects
            offer = offer_qs.filter(id=offer_id).first()
            if offer is None:
                raise TomatoAPIError(code="OFFER_NOT_FOUND", message=f"Offer '{offer_id}' not found.", http_status=404)
            if offer.rider_id != rider_id:
                raise TomatoAPIError(code="FORBIDDEN", message="Offer does not belong to this rider.", http_status=403)
            if offer.status != OfferStatus.PENDING:
                raise TomatoAPIError(
                    code="OFFER_NOT_PENDING",
                    message=f"Offer is not pending (status: {offer.status}).",
                    http_status=409,
                )
            offer.status = OfferStatus.REJECTED
            offer.responded_at = now
            offer.save(update_fields=["status", "responded_at"])
            Order.objects.filter(id=offer.order_id, assigned_rider__isnull=True, status=OrderStatus.READY).update(
                dispatch_next_attempt_at=now
            )
    wake_dispatch_worker()
    return {"offer_id": str(offer_id), "order_id": str(offer.order_id), "status": "REJECTED"}


def get_rider_active_offers(rider_id: str, principal: TomatoPrincipal) -> list[dict[str, Any]]:
    if principal.role == ActorRole.RIDER and principal.id != rider_id:
        raise TomatoAPIError(
            code="FORBIDDEN",
            message="Riders can only inspect their own offers.",
            http_status=403,
        )
    now = db_now()
    offers = (
        DispatchOffer.objects.filter(
            rider_id=rider_id,
            status=OfferStatus.PENDING,
            expires_at__gt=now,
            order__status=OrderStatus.READY,
            order__assigned_rider__isnull=True,
        )
        .select_related("order")
        .order_by("created_at")
    )
    return [
        {
            "offer_id": str(o.id),
            "order_id": str(o.order_id),
            "expires_at": o.expires_at.isoformat(),
            "distance_km": round(o.distance_km, 3),
            "detour_km": round(o.detour_km, 3),
            "is_batched": o.is_batched,
        }
        for o in offers
    ]
