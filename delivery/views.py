from __future__ import annotations

import math
import uuid

from django.conf import settings
from django.db import connection
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.auth import TomatoPrincipal, issue_token, require_roles
from core.exceptions import TomatoAPIError
from core.geo import calculate_order_eta_seconds
from core.location_store import count_online_riders, update_rider_location
from core.rate_limit import enforce_rate_limit, get_redis_client
from core.realtime import publish_order_event
from delivery.ai_support import answer_support_question
from delivery.dispatch import compute_surge_ratio
from delivery.models import Actor, ActorRole, Order, OrderStatus
from delivery.serializers import (
    CreateOrderRequestSerializer,
    EvalActorsRequestSerializer,
    PaymentWebhookSchemaSerializer,
    RiderLocationRequestSerializer,
    SupportAskRequestSerializer,
    UpdateOrderStatusRequestSerializer,
)
from delivery.services import (
    accept_dispatch_offer,
    can_view_order,
    create_order_idempotent,
    db_now,
    get_rider_active_offers,
    process_payment_webhook,
    reject_dispatch_offer,
    serialize_order,
    transition_order_status,
)


class HealthView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(summary="Liveness probe", tags=["System"], responses={200: OpenApiTypes.OBJECT})
    def get(self, request):
        return Response({"status": "ok", "service": "tomato-backend"})


class ReadinessView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(
        summary="Readiness probe (DB, Redis, dispatch metrics)",
        tags=["System"],
        responses={200: OpenApiTypes.OBJECT, 503: OpenApiTypes.OBJECT},
    )
    def get(self, request):
        db_ok = False
        try:
            with connection.cursor() as cur:
                cur.execute("SELECT 1")
                db_ok = cur.fetchone()[0] == 1
        except Exception:
            db_ok = False

        redis_client = get_redis_client()
        redis_status = "disabled_memory_fallback"
        if redis_client is not None:
            try:
                redis_status = "ok" if redis_client.ping() else "error"
            except Exception:
                redis_status = "error"

        return Response(
            {
                "status": "ready" if db_ok else "degraded",
                "database": "ok" if db_ok else "error",
                "database_engine": connection.vendor,
                "redis": redis_status,
                "online_riders": count_online_riders(),
                "surge_ratio": compute_surge_ratio(),
                "eval_hooks_enabled": bool(settings.ENABLE_EVAL_HOOKS),
            },
            status=status.HTTP_200_OK if db_ok else status.HTTP_503_SERVICE_UNAVAILABLE,
        )


class EvalActorsView(APIView):
    """Exact evaluation test hook enabled via ENABLE_EVAL_HOOKS env flag."""

    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(
        summary="Seed test actors (riders, restaurants, customers) with JWT tokens",
        tags=["Evaluation Hooks"],
        request=EvalActorsRequestSerializer,
        responses={201: OpenApiTypes.OBJECT, 404: OpenApiTypes.OBJECT},
    )
    def post(self, request):
        if not getattr(settings, "ENABLE_EVAL_HOOKS", False):
            raise TomatoAPIError(
                code="EVAL_HOOKS_DISABLED",
                message="Eval actor hook is disabled in this environment.",
                http_status=404,
            )

        serializer = EvalActorsRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        base_lat = float(data["near"]["lat"])
        base_lng = float(data["near"]["lng"])
        rider_cap = int(data["rider_capacity"])

        riders_out: list[dict[str, object]] = []
        restaurants_out: list[dict[str, object]] = []
        customers_out: list[dict[str, object]] = []

        # Tiny deterministic spread (~100m-800m) so nearest-rider selection works realistically.
        def _offset(idx: int, scale: float = 0.002) -> tuple[float, float]:
            angle = idx * 2.399963229728653  # golden angle
            r = scale * math.sqrt(idx + 1)
            return (
                max(-89.9, min(89.9, base_lat + r * math.sin(angle))),
                max(-179.9, min(179.9, base_lng + r * math.cos(angle))),
            )

        rider_objs: list[Actor] = []
        for i in range(int(data["riders"])):
            rid = f"rider_{uuid.uuid4().hex[:12]}"
            lat, lng = _offset(i, scale=0.0015)
            rider_objs.append(
                Actor(
                    id=rid,
                    role=ActorRole.RIDER,
                    name=f"Rider {i + 1}",
                    capacity=rider_cap,
                    lat=lat,
                    lng=lng,
                )
            )
            token = issue_token(rid, ActorRole.RIDER, capacity=rider_cap)
            riders_out.append({"id": rid, "token": token, "capacity": rider_cap})
        if rider_objs:
            Actor.objects.bulk_create(rider_objs)
            for actor in rider_objs:
                update_rider_location(rider_id=actor.id, lat=actor.lat, lng=actor.lng)

        restaurant_objs: list[Actor] = []
        for i in range(int(data["restaurants"])):
            rest_id = f"rest_{uuid.uuid4().hex[:12]}"
            lat, lng = _offset(i, scale=0.001)
            restaurant_objs.append(
                Actor(
                    id=rest_id,
                    role=ActorRole.RESTAURANT,
                    name=f"Restaurant {i + 1}",
                    capacity=1,
                    lat=lat,
                    lng=lng,
                )
            )
            restaurants_out.append({"id": rest_id, "token": issue_token(rest_id, ActorRole.RESTAURANT)})
        if restaurant_objs:
            Actor.objects.bulk_create(restaurant_objs)

        customer_objs: list[Actor] = []
        for i in range(int(data["customers"])):
            cid = f"cust_{uuid.uuid4().hex[:12]}"
            lat, lng = _offset(i + 10, scale=0.0025)
            customer_objs.append(
                Actor(
                    id=cid,
                    role=ActorRole.CUSTOMER,
                    name=f"Customer {i + 1}",
                    capacity=1,
                    lat=lat,
                    lng=lng,
                )
            )
            customers_out.append({"id": cid, "token": issue_token(cid, ActorRole.CUSTOMER)})
        if customer_objs:
            Actor.objects.bulk_create(customer_objs)

        return Response(
            {
                "riders": riders_out,
                "restaurants": restaurants_out,
                "customers": customers_out,
            },
            status=status.HTTP_201_CREATED,
        )


class OrdersCreateView(APIView):
    permission_classes = [require_roles([ActorRole.CUSTOMER, ActorRole.ADMIN])]

    @extend_schema(
        summary="Create an order idempotently (requires Idempotency-Key header)",
        tags=["Orders"],
        parameters=[
            OpenApiParameter(
                name="Idempotency-Key",
                type=str,
                location=OpenApiParameter.HEADER,
                required=True,
                description="Client-generated unique key preventing duplicate orders on retries.",
            )
        ],
        request=CreateOrderRequestSerializer,
        responses={200: OpenApiTypes.OBJECT, 201: OpenApiTypes.OBJECT, 409: OpenApiTypes.OBJECT},
    )
    def post(self, request):
        enforce_rate_limit(request, scope="orders_create", limit_per_min=settings.RATE_LIMIT_ORDERS_PER_MIN)
        serializer = CreateOrderRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        idempotency_key = request.headers.get("Idempotency-Key", "")
        order, replayed = create_order_idempotent(
            principal=request.user,
            idempotency_key=idempotency_key,
            validated_data=serializer.validated_data,
        )
        payload = serialize_order(order)
        resp_status = status.HTTP_200_OK if replayed else status.HTTP_201_CREATED
        response = Response(payload, status=resp_status)
        if replayed:
            response["X-Idempotent-Replay"] = "true"
        return response


class OrderDetailView(APIView):
    @extend_schema(
        summary="Get order details (includes id, status, total, ETA, delay_reason)",
        tags=["Orders"],
        responses={200: OpenApiTypes.OBJECT, 403: OpenApiTypes.OBJECT, 404: OpenApiTypes.OBJECT},
    )
    def get(self, request, order_id: str):
        enforce_rate_limit(request, scope="default", limit_per_min=settings.RATE_LIMIT_DEFAULT_PER_MIN)
        order = Order.objects.filter(id=order_id).first()
        if order is None:
            raise TomatoAPIError(
                code="ORDER_NOT_FOUND",
                message=f"Order '{order_id}' not found.",
                http_status=404,
            )
        if not can_view_order(order, request.user):
            raise TomatoAPIError(
                code="FORBIDDEN",
                message="You do not have permission to view this order.",
                http_status=403,
            )
        return Response(serialize_order(order))


class OrderStatusView(APIView):
    @extend_schema(
        summary="Transition order state (strict state machine + payment gate + transactional outbox)",
        tags=["Orders"],
        request=UpdateOrderStatusRequestSerializer,
        responses={200: OpenApiTypes.OBJECT, 403: OpenApiTypes.OBJECT, 409: OpenApiTypes.OBJECT},
    )
    def post(self, request, order_id: str):
        enforce_rate_limit(request, scope="default", limit_per_min=settings.RATE_LIMIT_DEFAULT_PER_MIN)
        serializer = UpdateOrderStatusRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        order = transition_order_status(
            order_id=order_id,
            target_status=serializer.validated_data["status"],
            principal=request.user,
            reason=serializer.validated_data.get("reason", ""),
        )
        return Response(serialize_order(order))


class RiderLocationView(APIView):
    permission_classes = [require_roles([ActorRole.RIDER, ActorRole.ADMIN])]

    @extend_schema(
        summary="Ingest rider GPS ping (Redis GEO + 60s offline tracking + live SSE fan-out)",
        tags=["Riders"],
        request=RiderLocationRequestSerializer,
        responses={200: OpenApiTypes.OBJECT, 403: OpenApiTypes.OBJECT, 404: OpenApiTypes.OBJECT},
    )
    def post(self, request, rider_id: str):
        enforce_rate_limit(request, scope="rider_location", limit_per_min=settings.RATE_LIMIT_LOCATION_PER_MIN)
        principal: TomatoPrincipal = request.user
        if principal.role == ActorRole.RIDER and principal.id != rider_id:
            raise TomatoAPIError(
                code="FORBIDDEN",
                message="Riders can only update their own location.",
                http_status=403,
            )

        if not Actor.objects.filter(id=rider_id, role=ActorRole.RIDER, is_active=True).exists():
            raise TomatoAPIError(
                code="RIDER_NOT_FOUND",
                message=f"Active rider '{rider_id}' not found.",
                http_status=404,
            )

        serializer = RiderLocationRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data

        result = update_rider_location(
            rider_id=rider_id,
            lat=float(d["lat"]),
            lng=float(d["lng"]),
            client_ts=float(d["ts"]) if d.get("ts") is not None else None,
            accuracy_m=float(d["accuracy_m"]) if d.get("accuracy_m") is not None else None,
            heading=float(d["heading"]) if d.get("heading") is not None else None,
            speed_mps=float(d["speed_mps"]) if d.get("speed_mps") is not None else None,
        )

        notified_orders = 0
        if result.accepted and result.location is not None:
            now = db_now()
            active_orders = Order.objects.filter(
                assigned_rider_id=rider_id,
                status__in=[OrderStatus.READY, OrderStatus.PICKED_UP],
            )
            for order in active_orders:
                eta_seconds = calculate_order_eta_seconds(
                    status=order.status,
                    pickup_lat=order.pickup_lat,
                    pickup_lng=order.pickup_lng,
                    delivery_lat=order.delivery_lat,
                    delivery_lng=order.delivery_lng,
                    rider_lat=result.location.lat,
                    rider_lng=result.location.lng,
                )
                publish_order_event(
                    order_id=str(order.id),
                    event_type="location",
                    data={
                        "order_id": str(order.id),
                        "status": order.status,
                        "rider_id": rider_id,
                        "lat": result.location.lat,
                        "lng": result.location.lng,
                        "is_online": True,
                        "last_seen_ts": result.location.ts,
                        "eta_seconds": eta_seconds,
                        "eta_minutes": round(eta_seconds / 60.0, 1) if eta_seconds is not None else None,
                    },
                    terminal=False,
                )
                notified_orders += 1

        return Response(
            {
                "rider_id": rider_id,
                "accepted": result.accepted,
                "reason": result.reason,
                "storage": result.storage_backend,
                "is_online": result.location.is_online if result.location else False,
                "lat": result.location.lat if result.location else None,
                "lng": result.location.lng if result.location else None,
                "ts": result.location.ts if result.location else None,
                "notified_orders": notified_orders,
            }
        )


class RiderOffersListView(APIView):
    permission_classes = [require_roles([ActorRole.RIDER, ActorRole.ADMIN])]

    @extend_schema(
        summary="List active pending dispatch offers for a rider",
        tags=["Riders"],
        responses={200: OpenApiTypes.OBJECT, 403: OpenApiTypes.OBJECT},
    )
    def get(self, request, rider_id: str):
        enforce_rate_limit(request, scope="default", limit_per_min=settings.RATE_LIMIT_DEFAULT_PER_MIN)
        offers = get_rider_active_offers(rider_id, request.user)
        return Response({"offers": offers})


class RiderOfferAcceptView(APIView):
    permission_classes = [require_roles([ActorRole.RIDER, ActorRole.ADMIN])]

    @extend_schema(
        summary="Atomically accept a dispatch offer (lock + capacity + 30s timeout + fencing check)",
        tags=["Riders"],
        request=None,
        responses={200: OpenApiTypes.OBJECT, 403: OpenApiTypes.OBJECT, 409: OpenApiTypes.OBJECT},
    )
    def post(self, request, rider_id: str, offer_id: str):
        enforce_rate_limit(request, scope="default", limit_per_min=settings.RATE_LIMIT_DEFAULT_PER_MIN)
        result = accept_dispatch_offer(
            rider_id=rider_id,
            offer_id=offer_id,
            principal=request.user,
        )
        return Response(result)


class RiderOfferRejectView(APIView):
    permission_classes = [require_roles([ActorRole.RIDER, ActorRole.ADMIN])]

    @extend_schema(
        summary="Reject a pending offer and immediately re-dispatch order",
        tags=["Riders"],
        request=None,
        responses={200: OpenApiTypes.OBJECT, 403: OpenApiTypes.OBJECT, 409: OpenApiTypes.OBJECT},
    )
    def post(self, request, rider_id: str, offer_id: str):
        enforce_rate_limit(request, scope="default", limit_per_min=settings.RATE_LIMIT_DEFAULT_PER_MIN)
        result = reject_dispatch_offer(
            rider_id=rider_id,
            offer_id=offer_id,
            principal=request.user,
        )
        return Response(result)


class PaymentWebhookView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    parser_classes = []  # Preserve exact raw request bytes for HMAC-SHA256 verification!

    @extend_schema(
        summary="Signed payment webhook (raw-body HMAC-SHA256, replay window, idempotent)",
        tags=["Payments"],
        parameters=[
            OpenApiParameter(
                name="X-Signature",
                type=str,
                location=OpenApiParameter.HEADER,
                required=True,
                description='Format: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>',
            )
        ],
        request=PaymentWebhookSchemaSerializer,
        responses={200: OpenApiTypes.OBJECT, 400: OpenApiTypes.OBJECT, 401: OpenApiTypes.OBJECT},
    )
    def post(self, request):
        raw_body: bytes = request._request.body
        signature = request.headers.get("X-Signature")
        payload, http_status = process_payment_webhook(raw_body=raw_body, signature_header=signature)
        return Response(payload, status=http_status)


class SupportAskView(APIView):
    @extend_schema(
        summary="Grounded AI support (read-only tool calls, zero hallucination, ops delay classifier)",
        tags=["AI Support"],
        request=SupportAskRequestSerializer,
        responses={200: OpenApiTypes.OBJECT, 403: OpenApiTypes.OBJECT, 404: OpenApiTypes.OBJECT},
    )
    def post(self, request):
        enforce_rate_limit(request, scope="support", limit_per_min=settings.RATE_LIMIT_SUPPORT_PER_MIN)
        serializer = SupportAskRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = answer_support_question(
            order_id=serializer.validated_data["order_id"],
            question=serializer.validated_data["resolved_question"],
            principal=request.user,
        )
        return Response(result)
