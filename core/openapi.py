from __future__ import annotations

from typing import Any

ERROR_ENVELOPE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["error"],
    "properties": {
        "error": {
            "type": "object",
            "required": ["code", "message", "details", "request_id"],
            "properties": {
                "code": {"type": "string", "example": "INVALID_STATE_TRANSITION"},
                "message": {"type": "string", "example": "Cannot transition order from PLACED to READY."},
                "details": {"type": "object", "additionalProperties": True},
                "request_id": {"type": "string", "example": "9c3f1a4b2d7e41c8a9f0"},
            },
        }
    },
}

ORDER_EXAMPLE: dict[str, Any] = {
    "id": "ord_4f8a2b91c0d34e17",
    "status": "READY",
    "total": 499.0,
    "currency": "INR",
    "payment_status": "SUCCEEDED",
    "customer_id": "cust_a1b2c3d4e5f6",
    "restaurant_id": "rest_f6e5d4c3b2a1",
    "assigned_rider_id": "rider_112233445566",
    "items": [{"name": "Chicken Biryani", "quantity": 1, "unit_price": "499.00"}],
    "pickup": {"lat": 28.6139, "lng": 77.209},
    "delivery": {"lat": 28.6225, "lng": 77.2185},
    "rider_location": {
        "lat": 28.6152,
        "lng": 77.2104,
        "is_online": True,
        "last_seen_ts": 1735210123.4,
    },
    "eta_seconds": 420,
    "eta_minutes": 7.0,
    "delay_reason": "ON_TIME",
    "is_late": False,
    "elapsed_seconds": 285,
    "fencing_token": 1,
    "version": 4,
    "cancel_reason": "",
    "timestamps": {
        "created_at": "2026-12-26T18:00:00+00:00",
        "paid_at": "2026-12-26T18:00:12+00:00",
        "accepted_at": "2026-12-26T18:00:20+00:00",
        "ready_at": "2026-12-26T18:04:10+00:00",
        "assigned_at": "2026-12-26T18:04:22+00:00",
        "picked_up_at": None,
        "delivered_at": None,
        "cancelled_at": None,
    },
    "created_at": "2026-12-26T18:00:00+00:00",
    "updated_at": "2026-12-26T18:04:22+00:00",
}

ENDPOINT_EXAMPLES: dict[tuple[str, str, str], dict[str, Any]] = {
    ("/health", "get", "200"): {"status": "ok", "service": "tomato-backend"},
    ("/ready", "get", "200"): {
        "status": "ready",
        "database": "ok",
        "database_engine": "postgresql",
        "redis": "ok",
        "online_riders": 100,
        "surge_ratio": 0.42,
        "eval_hooks_enabled": True,
    },
    ("/api/eval/actors", "post", "201"): {
        "riders": [{"id": "rider_112233445566", "token": "eyJhbGciOiJIUzI1NiIs...", "capacity": 2}],
        "restaurants": [{"id": "rest_f6e5d4c3b2a1", "token": "eyJhbGciOiJIUzI1NiIs..."}],
        "customers": [{"id": "cust_a1b2c3d4e5f6", "token": "eyJhbGciOiJIUzI1NiIs..."}],
    },
    ("/api/orders", "post", "201"): {**ORDER_EXAMPLE, "status": "PLACED", "payment_status": "PENDING", "assigned_rider_id": None, "rider_location": None},
    ("/api/orders", "post", "200"): {**ORDER_EXAMPLE, "status": "PLACED", "payment_status": "PENDING", "assigned_rider_id": None, "rider_location": None},
    ("/api/orders/{order_id}", "get", "200"): ORDER_EXAMPLE,
    ("/api/orders/{order_id}/status", "post", "200"): ORDER_EXAMPLE,
    ("/api/riders/{rider_id}/location", "post", "200"): {
        "rider_id": "rider_112233445566",
        "accepted": True,
        "reason": "accepted",
        "storage": "redis",
        "is_online": True,
        "lat": 28.6152,
        "lng": 77.2104,
        "ts": 1735210123.4,
        "notified_orders": 1,
    },
    ("/api/riders/{rider_id}/offers", "get", "200"): {
        "offers": [
            {
                "offer_id": "off_9a8b7c6d5e4f3210",
                "order_id": "ord_4f8a2b91c0d34e17",
                "expires_at": "2026-12-26T18:04:42+00:00",
                "distance_km": 0.642,
                "detour_km": 0.0,
                "is_batched": False,
            }
        ]
    },
    ("/api/riders/{rider_id}/offers/{offer_id}/accept", "post", "200"): {
        "offer_id": "off_9a8b7c6d5e4f3210",
        "order_id": "ord_4f8a2b91c0d34e17",
        "rider_id": "rider_112233445566",
        "status": "ACCEPTED",
        "order": ORDER_EXAMPLE,
    },
    ("/api/riders/{rider_id}/offers/{offer_id}/reject", "post", "200"): {
        "offer_id": "off_9a8b7c6d5e4f3210",
        "order_id": "ord_4f8a2b91c0d34e17",
        "status": "REJECTED",
    },
    ("/api/payments/webhook", "post", "200"): {
        "status": "ok",
        "processed": True,
        "event_id": "evt_001",
        "outcome": "payment_succeeded",
    },
    ("/api/support/ask", "post", "200"): {
        "order_id": "ord_4f8a2b91c0d34e17",
        "order_status": "READY",
        "answer": "Order ord_4f8a2b91c0d34e17 is currently READY (on track). Rider rider_112233445566 is online and moving. Current estimated ETA is 7.0 min.",
        "delay_reason": "ON_TIME",
        "is_late": False,
        "eta_seconds": 420,
        "grounded": True,
        "provider": "deterministic_tools",
        "tool_calls": [
            {"tool": "get_order_snapshot", "arguments": {"order_id": "ord_4f8a2b91c0d34e17"}, "result": {}},
            {"tool": "get_dispatch_audit", "arguments": {"order_id": "ord_4f8a2b91c0d34e17"}, "result": {}},
            {"tool": "get_live_tracking", "arguments": {"order_id": "ord_4f8a2b91c0d34e17"}, "result": {}},
        ],
    },
}

REQUEST_EXAMPLES: dict[tuple[str, str], dict[str, Any]] = {
    ("/api/eval/actors", "post"): {
        "riders": 5,
        "restaurants": 2,
        "customers": 3,
        "near": {"lat": 28.6139, "lng": 77.209},
        "rider_capacity": 2,
    },
    ("/api/orders", "post"): {
        "restaurant_id": "rest_f6e5d4c3b2a1",
        "items": [{"name": "Chicken Biryani", "quantity": 1, "unit_price": "499.00"}],
        "total": 499.0,
        "delivery_lat": 28.6225,
        "delivery_lng": 77.2185,
    },
    ("/api/orders/{order_id}/status", "post"): {
        "status": "READY",
        "reason": "Food packed and ready for pickup",
    },
    ("/api/riders/{rider_id}/location", "post"): {
        "lat": 28.6152,
        "lng": 77.2104,
        "ts": 1735210123.4,
        "accuracy_m": 8.0,
    },
    ("/api/payments/webhook", "post"): {
        "id": "evt_001",
        "type": "payment.succeeded",
        "data": {"order_id": "ord_4f8a2b91c0d34e17", "amount": 499.0},
    },
    ("/api/support/ask", "post"): {
        "order_id": "ord_4f8a2b91c0d34e17",
        "question": "Where is my order and why is it late?",
    },
}

ERROR_CODE_EXAMPLES: dict[str, dict[str, Any]] = {
    "400": {"error": {"code": "VALIDATION_ERROR", "message": "Invalid request payload or parameters.", "details": {}, "request_id": "9c3f1a4b2d7e41c8a9f0"}},
    "401": {"error": {"code": "UNAUTHORIZED", "message": "Authentication credentials were not provided.", "details": {}, "request_id": "9c3f1a4b2d7e41c8a9f0"}},
    "403": {"error": {"code": "FORBIDDEN", "message": "You do not have permission to access this resource.", "details": {}, "request_id": "9c3f1a4b2d7e41c8a9f0"}},
    "404": {"error": {"code": "ORDER_NOT_FOUND", "message": "Order not found.", "details": {}, "request_id": "9c3f1a4b2d7e41c8a9f0"}},
    "409": {"error": {"code": "OFFER_EXPIRED", "message": "Offer has expired and can no longer be accepted.", "details": {}, "request_id": "9c3f1a4b2d7e41c8a9f0"}},
    "429": {"error": {"code": "RATE_LIMITED", "message": "Rate limit exceeded. Try again shortly.", "details": {"retry_after_seconds": 12}, "request_id": "9c3f1a4b2d7e41c8a9f0"}},
}

SSE_TRACK_OPERATION: dict[str, Any] = {
    "get": {
        "operationId": "orders_track_sse",
        "summary": "Live order tracking & ETA stream (Server-Sent Events)",
        "description": (
            "Opens a lightweight async **Server-Sent Events (SSE)** stream on the ASGI event loop.\n\n"
            "**Authentication:** Pass `Authorization: Bearer <jwt>` **or** `?token=<jwt>` "
            "(for browser `EventSource` clients that cannot set headers).\n\n"
            "**Events emitted:**\n"
            "- `snapshot` — sent immediately upon connect with full current order state, rider position, and ETA.\n"
            "- `payment` — payment confirmation state change.\n"
            "- `offer_created` — dispatch worker offered the order to a rider.\n"
            "- `rider_assigned` — rider atomically accepted the order.\n"
            "- `location` — live rider GPS ping + recalculated 2-leg/1-leg ETA (coalesced per slow client: latest coordinate wins).\n"
            "- `status` — order state transition (`READY`, `PICKED_UP`, `DELIVERED`, `CANCELLED`).\n"
            "- `: keepalive` — SSE comment frame sent every 15s.\n\n"
            "The stream closes automatically once the order reaches `DELIVERED` or `CANCELLED`."
        ),
        "tags": ["Orders"],
        "security": [{"BearerAuth": []}, {}],
        "parameters": [
            {
                "name": "order_id",
                "in": "path",
                "required": True,
                "schema": {"type": "string"},
                "description": "Order ID to track.",
            },
            {
                "name": "token",
                "in": "query",
                "required": False,
                "schema": {"type": "string"},
                "description": "Optional JWT token query parameter for EventSource clients.",
            },
        ],
        "responses": {
            "200": {
                "description": "text/event-stream delivering live order updates and ETA.",
                "content": {
                    "text/event-stream": {
                        "schema": {"type": "string"},
                        "example": (
                            'event: snapshot\n'
                            'data: {"id":"ord_4f8a2b91c0d34e17","status":"READY","total":499.0,"eta_seconds":420,"eta_minutes":7.0}\n\n'
                            'event: location\n'
                            'data: {"order_id":"ord_4f8a2b91c0d34e17","status":"PICKED_UP","rider_id":"rider_112233445566","lat":28.6181,"lng":77.2134,"is_online":true,"eta_seconds":210,"eta_minutes":3.5}\n\n'
                            ': keepalive\n\n'
                        ),
                    }
                },
            },
            "401": {
                "description": "Missing or invalid JWT token.",
                "content": {
                    "application/json": {
                        "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        "example": ERROR_CODE_EXAMPLES["401"],
                    }
                },
            },
            "403": {
                "description": "Caller does not own or serve this order.",
                "content": {
                    "application/json": {
                        "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        "example": ERROR_CODE_EXAMPLES["403"],
                    }
                },
            },
            "404": {
                "description": "Order not found.",
                "content": {
                    "application/json": {
                        "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                        "example": ERROR_CODE_EXAMPLES["404"],
                    }
                },
            },
        },
    }
}


def enrich_openapi_schema(result: dict[str, Any], generator, request, public) -> dict[str, Any]:
    """Post-processing hook that registers ErrorEnvelope, injects the async SSE tracking
    endpoint, and attaches concrete request/response examples to every operation in /docs."""
    components = result.setdefault("components", {})
    schemas = components.setdefault("schemas", {})
    schemas["ErrorEnvelope"] = ERROR_ENVELOPE_SCHEMA

    paths = result.setdefault("paths", {})
    # Inject raw async SSE view (drf-spectacular skips non-DRF views by default).
    paths["/api/orders/{order_id}/track"] = SSE_TRACK_OPERATION

    for path, path_item in paths.items():
        if path == "/api/orders/{order_id}/track":
            continue
        for method, op in path_item.items():
            if not isinstance(op, dict) or method.lower() not in {"get", "post", "put", "patch", "delete"}:
                continue
            m = method.lower()

            # Attach request example if defined
            req_example = REQUEST_EXAMPLES.get((path, m))
            if req_example is not None:
                req_content = op.get("requestBody", {}).get("content", {})
                if "application/json" in req_content:
                    req_content["application/json"]["example"] = req_example

            # Attach success & error response examples
            responses = op.setdefault("responses", {})
            for status_code, resp_obj in responses.items():
                if not isinstance(resp_obj, dict):
                    continue
                content = resp_obj.setdefault("content", {})
                json_media = content.setdefault("application/json", {"schema": {"type": "object"}})

                ex = ENDPOINT_EXAMPLES.get((path, m, str(status_code)))
                if ex is not None:
                    json_media["example"] = ex
                elif str(status_code) in ERROR_CODE_EXAMPLES:
                    json_media["schema"] = {"$ref": "#/components/schemas/ErrorEnvelope"}
                    json_media["example"] = ERROR_CODE_EXAMPLES[str(status_code)]

            # Ensure consistent 429 error is documented for rate-limited endpoints
            if path.startswith("/api/") and path not in {"/api/eval/actors", "/api/payments/webhook"}:
                if "429" not in responses:
                    responses["429"] = {
                        "description": "Rate limit exceeded (includes Retry-After header).",
                        "content": {
                            "application/json": {
                                "schema": {"$ref": "#/components/schemas/ErrorEnvelope"},
                                "example": ERROR_CODE_EXAMPLES["429"],
                            }
                        },
                    }

    return result
