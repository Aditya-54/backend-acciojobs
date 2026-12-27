from __future__ import annotations

import logging
import signal
import threading
import time
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, close_old_connections, connection, transaction

from core.geo import calculate_batch_detour_km
from core.location_store import (
    count_online_riders,
    find_nearest_online_riders,
    get_rider_location,
    prune_offline_riders,
)
from core.queue import dequeue_dispatch_job, enqueue_dispatch_job
from core.realtime import publish_order_event
from delivery.models import (
    Actor,
    ActorRole,
    DispatchOffer,
    OfferStatus,
    Order,
    OrderStatus,
    OutboxEvent,
    OutboxStatus,
)
from delivery.services import concurrency_guard, db_now, serialize_order

logger = logging.getLogger(__name__)

_EMBEDDED_LOCK = threading.Lock()
_EMBEDDED_THREAD: threading.Thread | None = None
_STOP_EVENT = threading.Event()


def compute_surge_ratio(now=None) -> float:
    """Demand-to-supply ratio = unassigned READY orders / max(1, online riders)."""
    ready_unassigned = Order.objects.filter(status=OrderStatus.READY, assigned_rider__isnull=True).count()
    online = count_online_riders(now_ts=now.timestamp() if now else None)
    return round(ready_unassigned / max(1, online), 3)


def _radius_for_attempt(attempt_index: int, surge_ratio: float) -> float:
    steps = list(getattr(settings, "DISPATCH_RADIUS_STEPS_KM", [3.0, 6.0, 10.0, 15.0, 25.0]))
    if not steps:
        steps = [3.0, 6.0, 10.0, 15.0, 25.0]
    idx = min(max(0, attempt_index), len(steps) - 1)
    # Surge-aware boost: bump search radius by 1 tier under high demand!
    if surge_ratio >= float(settings.DISPATCH_SURGE_RATIO_THRESHOLD) and idx < len(steps) - 1:
        idx += 1
    return float(steps[idx])


def relay_outbox_events(batch_size: int = 50) -> int:
    """Transactional Outbox relay using SKIP LOCKED on PostgreSQL."""
    now = db_now()
    published = 0
    with concurrency_guard():
        with transaction.atomic():
            qs = OutboxEvent.objects.filter(status=OutboxStatus.PENDING).order_by("created_at")
            if connection.vendor == "postgresql":
                qs = qs.select_for_update(skip_locked=True)
            events = list(qs[:batch_size])
            for evt in events:
                try:
                    if evt.event_type == "ORDER_READY_FOR_DISPATCH":
                        enqueue_dispatch_job({"order_id": evt.payload.get("order_id") or str(evt.order_id)})
                    evt.status = OutboxStatus.PUBLISHED
                    evt.published_at = now
                    evt.attempts += 1
                    evt.save(update_fields=["status", "published_at", "attempts"])
                    published += 1
                except Exception as exc:
                    evt.attempts += 1
                    evt.last_error = str(exc)[:500]
                    if evt.attempts >= 10:
                        evt.status = OutboxStatus.FAILED
                    evt.save(update_fields=["attempts", "last_error", "status"])
    return published


def expire_stale_offers() -> int:
    """Expires offers past their 30s timeout OR held by riders who went silent > 60s."""
    now = db_now()
    now_ts = now.timestamp()
    expired_order_ids: set[str] = set()
    expired_count = 0

    with concurrency_guard():
        with transaction.atomic():
            qs = DispatchOffer.objects.filter(status=OfferStatus.PENDING)
            if connection.vendor == "postgresql":
                qs = qs.select_for_update(skip_locked=True)
            pending_offers = list(qs[:200])

            for offer in pending_offers:
                is_timed_out = offer.expires_at <= now
                is_rider_offline = False
                if not is_timed_out:
                    loc = get_rider_location(offer.rider_id, now_ts=now_ts)
                    if loc is not None and not loc.is_online:
                        is_rider_offline = True

                if is_timed_out or is_rider_offline:
                    offer.status = OfferStatus.EXPIRED
                    offer.responded_at = now
                    offer.save(update_fields=["status", "responded_at"])
                    expired_order_ids.add(str(offer.order_id))
                    expired_count += 1

            if expired_order_ids:
                Order.objects.filter(
                    id__in=list(expired_order_ids),
                    status=OrderStatus.READY,
                    assigned_rider__isnull=True,
                ).update(dispatch_next_attempt_at=now)

    for oid in expired_order_ids:
        enqueue_dispatch_job({"order_id": oid})

    return expired_count


def _select_best_candidate(order: Order, radius_km: float, now) -> tuple[Actor, float, float, bool, float] | None:
    """Selects nearest available online rider with capacity & optional FoodMatch detour batching.
    Returns (rider, distance_km, detour_km, is_batched, score) or None."""
    nearby = find_nearest_online_riders(
        lat=order.pickup_lat,
        lng=order.pickup_lng,
        radius_km=radius_km,
        limit=60,
        now_ts=now.timestamp(),
    )
    if not nearby:
        return None

    candidate_ids = [r.rider_id for r in nearby]
    dist_map = {r.rider_id: r for r in nearby}

    # Exclude riders who already expired/rejected/cancelled an offer on this order to avoid spam.
    excluded_riders = set(
        DispatchOffer.objects.filter(
            order_id=order.id,
            status__in=[OfferStatus.EXPIRED, OfferStatus.REJECTED, OfferStatus.CANCELLED],
        ).values_list("rider_id", flat=True)
    )
    # Also skip riders who currently hold an unexpired pending offer on another order (fairness + no spam).
    busy_pending_riders = set(
        DispatchOffer.objects.filter(
            rider_id__in=candidate_ids,
            status=OfferStatus.PENDING,
            expires_at__gt=now,
        ).values_list("rider_id", flat=True)
    )

    actors = {
        a.id: a
        for a in Actor.objects.filter(id__in=candidate_ids, role=ActorRole.RIDER, is_active=True)
    }

    # Pre-fetch active orders for potential batching (capacity >= 2).
    active_orders_by_rider: dict[str, list[Order]] = {}
    batch_candidate_ids = [
        aid for aid, a in actors.items() if a.active_orders_count > 0 and a.active_orders_count < a.capacity
    ]
    if batch_candidate_ids:
        active_qs = Order.objects.filter(
            assigned_rider_id__in=batch_candidate_ids,
            status__in=[OrderStatus.READY, OrderStatus.PICKED_UP],
        )
        for ao in active_qs:
            active_orders_by_rider.setdefault(ao.assigned_rider_id, []).append(ao)  # type: ignore[arg-type]

    max_detour = float(settings.DISPATCH_BATCH_MAX_DETOUR_KM)
    best: tuple[Actor, float, float, bool, float] | None = None

    for near in nearby:
        rid = near.rider_id
        if rid in excluded_riders or rid in busy_pending_riders:
            continue
        actor = actors.get(rid)
        if actor is None:
            continue
        if actor.active_orders_count >= actor.capacity:
            continue

        detour_km = 0.0
        is_batched = False
        if actor.active_orders_count > 0:
            active_orders = active_orders_by_rider.get(rid, [])
            if active_orders:
                first_active = active_orders[0]
                detour_km = calculate_batch_detour_km(
                    rider_lat=near.lat,
                    rider_lng=near.lng,
                    active_pickup_lat=first_active.pickup_lat,
                    active_pickup_lng=first_active.pickup_lng,
                    active_delivery_lat=first_active.delivery_lat,
                    active_delivery_lng=first_active.delivery_lng,
                    active_picked_up=(first_active.status == OrderStatus.PICKED_UP),
                    new_pickup_lat=order.pickup_lat,
                    new_pickup_lng=order.pickup_lng,
                    new_delivery_lat=order.delivery_lat,
                    new_delivery_lng=order.delivery_lng,
                )
                if detour_km > max_detour:
                    continue
                is_batched = True

        # Lower score is better: distance + detour penalty (idle riders beat high-detour batch riders).
        score = near.distance_km + (1.5 * detour_km)
        if best is None or score < best[4]:
            best = (actor, near.distance_km, detour_km, is_batched, score)

    return best


def dispatch_single_order(order_id: str) -> DispatchOffer | None:
    """Attempts to create a single 30s offer for a READY unassigned order with fencing token safety."""
    now = db_now()
    surge_ratio = compute_surge_ratio(now=now)
    offer_created: DispatchOffer | None = None
    rt_payload: dict | None = None

    with concurrency_guard():
        with transaction.atomic():
            order_qs = Order.objects.select_for_update() if connection.vendor == "postgresql" else Order.objects
            order = order_qs.filter(id=order_id).first()
            if order is None:
                return None
            if order.status != OrderStatus.READY or order.assigned_rider_id is not None:
                return None

            # Already has an active unexpired pending offer -> do nothing!
            active_offer = DispatchOffer.objects.filter(
                order_id=order.id,
                status=OfferStatus.PENDING,
                expires_at__gt=now,
            ).first()
            if active_offer is not None:
                return None

            radius_km = _radius_for_attempt(order.dispatch_attempts, surge_ratio)
            candidate = _select_best_candidate(order, radius_km, now)

            if candidate is None:
                order.dispatch_attempts += 1
                order.dispatch_radius_km = radius_km
                max_retries = int(settings.DISPATCH_MAX_RETRIES)
                # Exponential backoff capped at 10s so new riders are picked up quickly
                backoff_s = min(10.0, 1.5 * (1.4 ** min(order.dispatch_attempts, 6)))
                if order.dispatch_attempts >= max_retries:
                    order.dispatch_exhausted = True
                    order.dispatch_next_attempt_at = now + timedelta(seconds=15)
                else:
                    order.dispatch_next_attempt_at = now + timedelta(seconds=backoff_s)
                order.save(
                    update_fields=[
                        "dispatch_attempts",
                        "dispatch_radius_km",
                        "dispatch_next_attempt_at",
                        "dispatch_exhausted",
                        "updated_at",
                    ]
                )
                return None

            rider, dist_km, detour_km, is_batched, score = candidate
            new_token = order.fencing_token + 1
            timeout_s = int(settings.DISPATCH_OFFER_TIMEOUT_SECONDS)

            try:
                offer_created = DispatchOffer.objects.create(
                    id=f"off_{uuid.uuid4().hex[:16]}",
                    order=order,
                    rider=rider,
                    status=OfferStatus.PENDING,
                    fencing_token=new_token,
                    distance_km=dist_km,
                    detour_km=detour_km,
                    score=score,
                    is_batched=is_batched,
                    created_at=now,
                    expires_at=now + timedelta(seconds=timeout_s),
                )
            except IntegrityError:
                # Hard DB constraint uniq_pending_offer_per_order protected against a parallel worker!
                return None

            order.fencing_token = new_token
            order.dispatch_attempts += 1
            order.dispatch_radius_km = radius_km
            order.dispatch_exhausted = False
            order.dispatch_next_attempt_at = now + timedelta(seconds=timeout_s + 1)
            order.save(
                update_fields=[
                    "fencing_token",
                    "dispatch_attempts",
                    "dispatch_radius_km",
                    "dispatch_exhausted",
                    "dispatch_next_attempt_at",
                    "updated_at",
                ]
            )
            rt_payload = serialize_order(order, now=now)
            rt_payload["offer"] = {
                "offer_id": str(offer_created.id),
                "rider_id": str(rider.id),
                "distance_km": round(dist_km, 3),
                "detour_km": round(detour_km, 3),
                "is_batched": is_batched,
                "expires_at": offer_created.expires_at.isoformat(),
                "surge_ratio": surge_ratio,
            }

    if rt_payload is not None and offer_created is not None:
        publish_order_event(
            order_id=str(order_id),
            event_type="offer_created",
            data=rt_payload,
            terminal=False,
        )

    return offer_created


def run_dispatch_cycle(limit: int = 50) -> dict[str, int]:
    """Single deterministic dispatch cycle: outbox relay -> expiry sweep -> dispatch queued & orphaned orders."""
    relayed = relay_outbox_events(batch_size=limit)
    expired = expire_stale_offers()

    dispatched = 0
    seen_ids: set[str] = set()

    # Drain fast queue first
    for _ in range(limit):
        job = dequeue_dispatch_job(timeout_seconds=0.05)
        if not job:
            break
        oid = str(job.get("order_id", "")).strip()
        if not oid or oid in seen_ids:
            continue
        seen_ids.add(oid)
        if dispatch_single_order(oid) is not None:
            dispatched += 1

    # Sweeper: catch any READY unassigned order due for retry/recovery (even after worker restart!)
    now = db_now()
    due_orders = list(
        Order.objects.filter(
            status=OrderStatus.READY,
            assigned_rider__isnull=True,
        )
        .filter(dispatch_next_attempt_at__lte=now)
        .exclude(id__in=list(seen_ids))
        .order_by("dispatch_next_attempt_at", "created_at")
        .values_list("id", flat=True)[:limit]
    )
    for oid in due_orders:
        if dispatch_single_order(str(oid)) is not None:
            dispatched += 1

    return {"relayed": relayed, "expired": expired, "dispatched": dispatched}


def run_worker_forever(stop_event: threading.Event | None = None) -> None:
    stop = stop_event or _STOP_EVENT
    poll_interval = max(0.1, float(getattr(settings, "DISPATCH_WORKER_POLL_INTERVAL", 0.5)))
    last_prune = time.monotonic()
    logger.info("Tomato async dispatch worker started (poll=%.2fs).", poll_interval)

    while not stop.is_set():
        try:
            close_old_connections()
            run_dispatch_cycle(limit=50)
            now_mono = time.monotonic()
            if now_mono - last_prune >= 60.0:
                pruned = prune_offline_riders()
                if pruned:
                    logger.info("Pruned %d stale offline riders from location store.", pruned)
                last_prune = now_mono
        except Exception as exc:
            logger.exception("Dispatch worker cycle error: %s", exc)
        stop.wait(timeout=poll_interval)

    logger.info("Tomato async dispatch worker stopped cleanly.")


def start_embedded_worker() -> None:
    """Starts the background dispatch worker thread once (useful for single-dyno deployments).
    Dispatch NEVER runs inside HTTP requests."""
    global _EMBEDDED_THREAD
    with _EMBEDDED_LOCK:
        if _EMBEDDED_THREAD is not None and _EMBEDDED_THREAD.is_alive():
            return
        _STOP_EVENT.clear()
        _EMBEDDED_THREAD = threading.Thread(
            target=run_worker_forever,
            args=(_STOP_EVENT,),
            name="tomato-dispatch-worker",
            daemon=True,
        )
        _EMBEDDED_THREAD.start()
        try:
            signal.signal(signal.SIGTERM, lambda *_: _STOP_EVENT.set())
        except ValueError:
            pass
