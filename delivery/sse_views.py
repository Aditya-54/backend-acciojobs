from __future__ import annotations

import asyncio

from asgiref.sync import sync_to_async
from django.conf import settings
from django.http import JsonResponse, StreamingHttpResponse
from rest_framework.exceptions import AuthenticationFailed

from core.auth import decode_token, extract_bearer_token
from core.exceptions import build_error_payload
from core.realtime import TERMINAL_STATUSES, ensure_realtime_listener, format_sse_frame, hub
from delivery.models import Order
from delivery.services import can_view_order, serialize_order


async def order_track_sse_view(request, order_id: str):
    """Async SSE endpoint (GET /api/orders/:id/track).
    Runs on the ASGI event loop — thousands of idle tracking streams share minimal RAM
    instead of holding OS threads. Uses 'latest-coordinate-wins' coalescing backpressure."""
    if request.method != "GET":
        return JsonResponse(
            build_error_payload(
                code="METHOD_NOT_ALLOWED",
                message="Only GET is supported for SSE tracking.",
                request_id=getattr(request, "request_id", ""),
            ),
            status=405,
        )

    token = extract_bearer_token(request.headers.get("Authorization")) or request.GET.get("token", "").strip()
    if not token:
        return JsonResponse(
            build_error_payload(
                code="UNAUTHORIZED",
                message="Authentication token required (Bearer header or ?token= query param).",
                request_id=getattr(request, "request_id", ""),
            ),
            status=401,
        )

    try:
        principal = decode_token(token)
    except AuthenticationFailed as exc:
        return JsonResponse(
            build_error_payload(
                code="UNAUTHORIZED",
                message=str(exc.detail),
                request_id=getattr(request, "request_id", ""),
            ),
            status=401,
        )

    def _load_authorized_snapshot():
        order = Order.objects.filter(id=order_id).first()
        if order is None:
            return ("not_found", None)
        if not can_view_order(order, principal):
            return ("forbidden", None)
        return ("ok", serialize_order(order))

    outcome, snapshot = await sync_to_async(_load_authorized_snapshot, thread_sensitive=True)()
    if outcome == "not_found":
        return JsonResponse(
            build_error_payload(
                code="ORDER_NOT_FOUND",
                message=f"Order '{order_id}' not found.",
                request_id=getattr(request, "request_id", ""),
            ),
            status=404,
        )
    if outcome == "forbidden":
        return JsonResponse(
            build_error_payload(
                code="FORBIDDEN",
                message="You do not have permission to track this order.",
                request_id=getattr(request, "request_id", ""),
            ),
            status=403,
        )

    ensure_realtime_listener()
    heartbeat_seconds = max(1.0, float(getattr(settings, "SSE_HEARTBEAT_SECONDS", 15.0)))
    loop = asyncio.get_running_loop()
    subscriber = hub.subscribe(str(order_id), loop)

    async def event_stream():
        try:
            yield format_sse_frame("snapshot", snapshot)
            if snapshot.get("status") in TERMINAL_STATUSES:
                return

            while True:
                while subscriber.has_data():
                    event = subscriber.pop_next()
                    if event is None:
                        continue
                    yield format_sse_frame(event.get("event", "update"), event.get("data", {}))
                    if event.get("terminal"):
                        return

                subscriber.notify_event.clear()
                try:
                    await asyncio.wait_for(subscriber.notify_event.wait(), timeout=heartbeat_seconds)
                except asyncio.TimeoutError:
                    # Lightweight keepalive comment detects dead sockets and satisfies proxies.
                    yield b": keepalive\n\n"
        except asyncio.CancelledError:
            return
        finally:
            hub.unsubscribe(str(order_id), subscriber)

    response = StreamingHttpResponse(event_stream(), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache, no-transform"
    response["X-Accel-Buffering"] = "no"
    return response
