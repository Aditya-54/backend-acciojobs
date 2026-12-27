from __future__ import annotations

import uuid

from django.db import models
from django.db.models import Q


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


class ActorRole(models.TextChoices):
    CUSTOMER = "customer", "Customer"
    RESTAURANT = "restaurant", "Restaurant"
    RIDER = "rider", "Rider"
    ADMIN = "admin", "Admin"


class Actor(models.Model):
    id = models.CharField(max_length=64, primary_key=True)
    role = models.CharField(max_length=16, choices=ActorRole.choices, db_index=True)
    name = models.CharField(max_length=120, blank=True, default="")
    # Riders carry capacity & atomic active order count (locked with SELECT FOR UPDATE on accept/deliver).
    capacity = models.PositiveSmallIntegerField(default=1)
    active_orders_count = models.PositiveIntegerField(default=0)
    # Default location for restaurants / customers (and initial seed position for eval riders).
    lat = models.FloatField(null=True, blank=True)
    lng = models.FloatField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "tomato_actors"
        constraints = [
            models.CheckConstraint(
                condition=Q(capacity__gte=1),
                name="actor_capacity_gte_1",
            ),
        ]
        indexes = [
            models.Index(fields=["role", "is_active"]),
        ]

    def __str__(self) -> str:
        return f"{self.role}:{self.id}"


class OrderStatus(models.TextChoices):
    PLACED = "PLACED", "Placed"
    ACCEPTED = "ACCEPTED", "Accepted"
    READY = "READY", "Ready"
    PICKED_UP = "PICKED_UP", "Picked Up"
    DELIVERED = "DELIVERED", "Delivered"
    CANCELLED = "CANCELLED", "Cancelled"


class PaymentStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    SUCCEEDED = "SUCCEEDED", "Succeeded"
    FAILED = "FAILED", "Failed"
    REFUND_REQUIRED = "REFUND_REQUIRED", "Refund Required"


class Order(models.Model):
    id = models.CharField(max_length=64, primary_key=True, default=uuid.uuid4)
    customer = models.ForeignKey(
        Actor,
        on_delete=models.PROTECT,
        related_name="customer_orders",
    )
    restaurant = models.ForeignKey(
        Actor,
        on_delete=models.PROTECT,
        related_name="restaurant_orders",
    )
    assigned_rider = models.ForeignKey(
        Actor,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="rider_orders",
    )

    idempotency_key = models.CharField(max_length=128)
    request_hash = models.CharField(max_length=64)

    status = models.CharField(
        max_length=16,
        choices=OrderStatus.choices,
        default=OrderStatus.PLACED,
        db_index=True,
    )
    payment_status = models.CharField(
        max_length=20,
        choices=PaymentStatus.choices,
        default=PaymentStatus.PENDING,
        db_index=True,
    )
    payment_event_id = models.CharField(max_length=128, blank=True, default="")
    paid_at = models.DateTimeField(null=True, blank=True)

    items = models.JSONField(default=list)
    total = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=8, default="INR")

    pickup_lat = models.FloatField()
    pickup_lng = models.FloatField()
    delivery_lat = models.FloatField()
    delivery_lng = models.FloatField()

    # Dispatch safety: monotonic fencing token prevents stale/paused workers from overwriting newer dispatches.
    fencing_token = models.PositiveIntegerField(default=0)
    dispatch_attempts = models.PositiveIntegerField(default=0)
    dispatch_radius_km = models.FloatField(default=3.0)
    dispatch_next_attempt_at = models.DateTimeField(null=True, blank=True, db_index=True)
    dispatch_exhausted = models.BooleanField(default=False)

    # Optimistic concurrency version incremented on state/assignment changes.
    version = models.PositiveIntegerField(default=1)

    cancel_reason = models.CharField(max_length=255, blank=True, default="")
    cancelled_by_role = models.CharField(max_length=16, blank=True, default="")
    notes = models.CharField(max_length=500, blank=True, default="")

    accepted_at = models.DateTimeField(null=True, blank=True)
    ready_at = models.DateTimeField(null=True, blank=True)
    assigned_at = models.DateTimeField(null=True, blank=True)
    picked_up_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "tomato_orders"
        constraints = [
            models.UniqueConstraint(
                fields=["customer", "idempotency_key"],
                name="uniq_customer_idempotency_key",
            ),
            models.CheckConstraint(
                condition=Q(total__gt=0),
                name="order_total_gt_0",
            ),
        ]
        indexes = [
            models.Index(fields=["status", "assigned_rider", "dispatch_next_attempt_at"]),
            models.Index(fields=["restaurant", "status"]),
            models.Index(fields=["customer", "created_at"]),
        ]

    def __str__(self) -> str:
        return f"Order({self.id}, {self.status})"


class OrderAssignment(models.Model):
    """Hard DB uniqueness barrier: an order can have AT MOST ONE assignment row."""

    id = models.BigAutoField(primary_key=True)
    order = models.OneToOneField(
        Order,
        on_delete=models.CASCADE,
        related_name="assignment",
    )
    rider = models.ForeignKey(
        Actor,
        on_delete=models.PROTECT,
        related_name="assignments",
    )
    offer_id = models.CharField(max_length=64)
    fencing_token = models.PositiveIntegerField(default=0)
    detour_km = models.FloatField(default=0.0)
    assigned_at = models.DateTimeField()
    released_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "tomato_order_assignments"


class OfferStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    ACCEPTED = "ACCEPTED", "Accepted"
    REJECTED = "REJECTED", "Rejected"
    EXPIRED = "EXPIRED", "Expired"
    CANCELLED = "CANCELLED", "Cancelled"


class DispatchOffer(models.Model):
    id = models.CharField(max_length=64, primary_key=True, default=uuid.uuid4)
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="offers",
    )
    rider = models.ForeignKey(
        Actor,
        on_delete=models.PROTECT,
        related_name="offers",
    )
    status = models.CharField(
        max_length=16,
        choices=OfferStatus.choices,
        default=OfferStatus.PENDING,
        db_index=True,
    )
    fencing_token = models.PositiveIntegerField(default=0)
    distance_km = models.FloatField(default=0.0)
    detour_km = models.FloatField(default=0.0)
    score = models.FloatField(default=0.0)
    is_batched = models.BooleanField(default=False)

    created_at = models.DateTimeField()
    expires_at = models.DateTimeField(db_index=True)
    responded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "tomato_dispatch_offers"
        constraints = [
            # At most one PENDING offer per order at any instant.
            models.UniqueConstraint(
                fields=["order"],
                condition=Q(status="PENDING"),
                name="uniq_pending_offer_per_order",
            ),
        ]
        indexes = [
            models.Index(fields=["rider", "status", "expires_at"]),
            models.Index(fields=["status", "expires_at"]),
            models.Index(fields=["order", "rider"]),
        ]

    def __str__(self) -> str:
        return f"Offer({self.id}, order={self.order_id}, rider={self.rider_id}, {self.status})"


class OutboxStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    PUBLISHED = "PUBLISHED", "Published"
    FAILED = "FAILED", "Failed"


class OutboxEvent(models.Model):
    """Transactional Outbox: guarantees READY/dispatch events commit atomically with DB state."""

    id = models.BigAutoField(primary_key=True)
    event_type = models.CharField(max_length=64, db_index=True)
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="outbox_events",
    )
    payload = models.JSONField(default=dict)
    dedupe_key = models.CharField(max_length=128, unique=True)
    status = models.CharField(
        max_length=16,
        choices=OutboxStatus.choices,
        default=OutboxStatus.PENDING,
        db_index=True,
    )
    attempts = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "tomato_outbox_events"
        indexes = [
            models.Index(fields=["status", "created_at"]),
        ]


class WebhookEvent(models.Model):
    """Idempotency ledger for payment provider webhooks."""

    id = models.BigAutoField(primary_key=True)
    event_id = models.CharField(max_length=128, unique=True)
    event_type = models.CharField(max_length=64)
    order = models.ForeignKey(
        Order,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="webhook_events",
    )
    payload = models.JSONField(default=dict)
    outcome = models.CharField(max_length=64, default="processed")
    signature_timestamp = models.BigIntegerField()
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "tomato_webhook_events"


class OrderStatusHistory(models.Model):
    """Immutable audit trail for state transitions (powers AI support & debugging)."""

    id = models.BigAutoField(primary_key=True)
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="status_history",
    )
    from_status = models.CharField(max_length=16, blank=True, default="")
    to_status = models.CharField(max_length=16)
    actor_id = models.CharField(max_length=64, blank=True, default="")
    actor_role = models.CharField(max_length=16, blank=True, default="")
    reason = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "tomato_order_status_history"
        indexes = [
            models.Index(fields=["order", "created_at"]),
        ]
