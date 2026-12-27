# Tomato Backend — Architecture

This document explains the module boundaries, data flows, concurrency guarantees, scaling choices, and failure-handling design behind **Tomato**.

---

## 1. High-Level Topology

Tomato runs as a **modular Django 5.2 + DRF + ASGI (Uvicorn)** application backed by **PostgreSQL** (ACID state & locks) and **Redis** (geospatial index, dispatch queue, Pub/Sub, rate limiting). The HTTP API and the async dispatch worker are completely decoupled; dispatch **never** executes inside an HTTP request.

```mermaid
flowchart LR
    C["Customer / Restaurant / Rider"] --> API["Django ASGI API (Uvicorn)\nJWT Auth · Validation · Rate Limit · /docs"]
    P["Payment Provider"] -->|"HMAC-SHA256 Webhook"| API

    API -->|"ACID Orders, Offers, Outbox, Webhooks"| PG[("PostgreSQL")]
    API -->|"GEOADD / ZADD / Rate Limit"| RD[("Redis")]

    W["Async Dispatch Worker\n(run_dispatch_worker / background loop)"] -->|"SKIP LOCKED Outbox & Expiry Sweep"| PG
    W -->|"GEOSEARCH (last_seen <= 60s)"| RD
    W -->|"offer_created / rider_assigned"| RD

    RD -->|"1 shared PSUBSCRIBE thread"| SSE["Async SSE Gateway\n(/api/orders/:id/track)"]
    SSE -->|"Coalesced GPS + Status + ETA"| C

    API --> AI["AI Support Module\n(Read-Only Scoped Tool Calls)"]
    AI --> PG
    AI --> RD
```

### Deployment Modes
- **Multi-process (production):** `uvicorn tomato.asgi:application` (web/SSE) + `python manage.py run_dispatch_worker` (dedicated worker), sharing PostgreSQL and Redis.
- **Single-service (free-tier cloud, e.g. Render):** Same ASGI container with `START_DISPATCH_WORKER_IN_PROCESS=true` (dispatch runs asynchronously in a dedicated background thread, still decoupled from HTTP requests).
- **Local fallback:** When `DATABASE_URL` or `REDIS_URL` are unset, the app falls back to SQLite (WAL mode + write mutex) and thread-safe in-memory GEO/queue/pub-sub/rate-limit stores so tests run with zero external services.

---

## 2. Module Boundaries

| Module | Responsibility |
|---|---|
| `tomato/` | Django settings (env-driven config), URL routing, ASGI/WSGI entrypoints |
| `core/auth.py` | Stateless JWT issuing/verification (`customer`, `restaurant`, `rider`, `admin`), role guards, OpenAPI security scheme |
| `core/exceptions.py` | Single consistent error envelope `{ "error": { "code", "message", "details", "request_id" } }`, request ID & security headers middleware |
| `core/geo.py` | Coordinate validation, Haversine distance, 2-leg/1-leg ETA calculation, *FoodMatch*-style route-detour batching cost |
| `core/location_store.py` | Redis `GEO` (`tomato:riders:geo`) + `last_seen` `ZSET` (`tomato:riders:last_seen`) + metadata hash with TTL, out-of-order rejection, configurable max-speed outlier check (`GPS_MAX_SPEED_MPS`), pruning |
| `core/queue.py` | Redis list dispatch queue + wake-up event (with thread-safe in-memory fallback) |
| `core/realtime.py` | Single shared Redis `PSUBSCRIBE` thread fanning out to bounded **latest-coordinate-wins coalescing** SSE subscribers |
| `core/rate_limit.py` | Redis + bounded in-memory sliding-window limiter (`429` + `Retry-After`) |
| `core/openapi.py` | `drf-spectacular` post-processing hook injecting `GET /api/orders/{order_id}/track` (SSE), `ErrorEnvelope`, and concrete JSON examples across all 13 endpoints |
| `delivery/models.py` | `Actor`, `Order`, `OrderAssignment`, `DispatchOffer`, `OutboxEvent`, `WebhookEvent`, `OrderStatusHistory` |
| `delivery/state_machine.py` | Legal transitions and per-transition role permissions |
| `delivery/services.py` | Idempotent order creation, strict status transition + atomic outbox write, HMAC webhook handler, deadlock-free atomic offer accept/reject |
| `delivery/dispatch.py` | Outbox relay (`SKIP LOCKED`), 30s expiry & early offline sweeper, surge-aware expanding radius, route-detour batching, orphan recovery |
| `delivery/ai_support.py` | Ownership-scoped read-only tool calls, deterministic ops delay classifier, optional Gemini / OpenAI-compatible LLM grounding with status verification and grounded fallback |
| `delivery/sse_views.py` | Async `StreamingHttpResponse` SSE endpoint (runs on the ASGI event loop) |
| `delivery/demo_view.py` | Lightweight ops console at `/demo` (gated by `ENABLE_EVAL_HOOKS=true`) |

---

## 3. Core Data Invariants (Database-Enforced)

Application checks are backed by hard relational constraints in PostgreSQL:

1. **No duplicate orders on retries:** `UNIQUE(customer_id, idempotency_key)` on `tomato_orders`, paired with a SHA-256 `request_hash` (`409 IDEMPOTENCY_KEY_CONFLICT` if the same key is reused with a different payload).
2. **At most one assignment per order:** `OrderAssignment` holds a `OneToOneField` (`UNIQUE(order_id)`) on `tomato_order_assignments`.
3. **At most one active pending offer per order:** Partial unique constraint `uniq_pending_offer_per_order` (`UNIQUE(order_id) WHERE status = 'PENDING'`) on `tomato_dispatch_offers`.
4. **No duplicate payment webhook processing:** `UNIQUE(event_id)` on `tomato_webhook_events`.
5. **No negative/zero totals or zero capacity:** `CHECK(total > 0)` and `CHECK(capacity >= 1)`.
6. **Reliable order-to-dispatch handoff:** `UNIQUE(dedupe_key)` on `tomato_outbox_events` committed inside the **same ACID transaction** as `status = READY`.

---

## 4. Concurrency Safety & Failure Handling

### Preventing Double Assignment & Capacity Overflow
Every `POST /api/riders/:id/offers/:offerId/accept` executes in one atomic database transaction with **deterministic lock ordering**:

```text
Lock Actor (Rider)  →  Lock Order  →  Lock DispatchOffer
```

Acquiring locks in a fixed order prevents deadlocks under parallel accepts. Inside the transaction we verify:
1. `offer.status == 'PENDING'` and `offer.expires_at > DB_NOW()` (PostgreSQL `NOW()`, eliminating app-server clock skew).
2. `order.status == 'READY'` and `order.assigned_rider_id IS NULL`.
3. `offer.fencing_token >= order.fencing_token` (blocks stale/paused "ghost" workers).
4. `rider.active_orders_count < rider.capacity`.
5. Insert `OrderAssignment` (`OneToOne` barrier).

On commit: sibling pending offers on that order are cancelled, `rider.active_orders_count` increments, and if the rider hits full capacity, any other pending offers they held are cancelled and immediately re-queued for other riders.

### Late Accept After 30s Timeout
We never rely solely on a background expiry timer. Expiration is enforced **atomically at write time** (`offer.expires_at <= now` → marks `EXPIRED`, schedules immediate re-dispatch, returns `409 OFFER_EXPIRED`).

### Dual-Write Crash Safety (Transactional Outbox)
Transitioning an order to `READY` writes both `orders.status = 'READY'` and an `OutboxEvent` row in the same database transaction. The dispatch worker relays pending rows using `SELECT ... FOR UPDATE SKIP LOCKED` and also sweeps any unassigned `READY` orders due for retry — so a crash mid-flight never strands an order.

### Rider Offline Edge Cases
- **Offline (>60s silent) while holding a pending offer:** The expiry sweeper cancels the offer early so the order moves to a live rider immediately.
- **Offline (>60s silent) after `PICKED_UP`:** We **never** auto-reassign food already in a rider's bag; instead we classify and surface `RIDER_OFFLINE` for ops and AI support.

---

## 5. Scaling Location Writes & Realtime Tracking

### High-Frequency GPS Ingestion (5s interval)
- Pings write to **Redis GEO + `last_seen` ZSET + expiring metadata hash** in a single pipeline (`~120–160 bytes/rider`, ~1.5 MB for 10,000 riders, zero PostgreSQL row-lock contention).
- Nearest-rider dispatch runs `GEOSEARCH ... SORT ASC` and filters out any rider whose `last_seen` score is older than **60 seconds**.
- Stale riders are pruned periodically to prevent unbounded memory growth.
- Out-of-order timestamps are dropped cleanly; impossible-jump outlier filtering is configurable via `GPS_MAX_SPEED_MPS` (set `0` for synthetic simulators, e.g. `25.0` for live street GPS).

### Realtime SSE Gateway & Backpressure
- `GET /api/orders/:id/track` is an **async ASGI view** (`StreamingHttpResponse`), avoiding thread-per-connection memory waste (~2–10 KB/stream).
- One shared Redis `PSUBSCRIBE` thread per web process receives events from any worker instance and fans out to local subscribers.
- Each subscriber uses a **bounded coalescing buffer** (*latest-coordinate-wins*): if a slow mobile client stalls, older intermediate GPS dots are overwritten while status transitions and terminal events are always preserved.
- A `: keepalive` comment every 15s detects dead sockets, and the stream closes cleanly on `DELIVERED` / `CANCELLED` or disconnect.

---

## 6. Security & Grounded AI Support

- **Auth & IDOR protection:** Every order, tracking stream, offer, location ping, and AI support query verifies both JWT role and resource ownership.
- **Payment webhook security:** Computes HMAC-SHA256 over raw request bytes (`<t>.<raw_body>`), compares with `hmac.compare_digest` (constant-time), rejects timestamps outside ±300s (replay protection), validates exact `Decimal` amount equality, deduplicates by `event_id`, and flags late payments arriving on `CANCELLED` orders as `REFUND_REQUIRED` without resurrecting the order.
- **Grounded AI support (`POST /api/support/ask`):** Executes 3 ownership-scoped read-only tools (`get_order_snapshot`, `get_dispatch_audit`, `get_live_tracking`) and a deterministic delay classifier (`ON_TIME`, `PAYMENT_PENDING`, `RESTAURANT_PREP_DELAY`, `NO_RIDER_AVAILABLE`, `OFFER_TIMEOUT_CHURN`, `RIDER_OFFLINE`, etc.). Optional Gemini / OpenAI-compatible LLM formatting runs at `temperature: 0` with a post-check requiring the real order status; if no key is configured or the LLM errors/rate-limits, a deterministic tool-synthesized response is returned so answers never hallucinate.
- **Rate limiting:** Sliding-window limits per scope (`orders_create`, `rider_location`, `support`, `default`) return `429` with `Retry-After`.
- **Eval hook gating:** `POST /api/eval/actors` and `/demo` return `404` unless `ENABLE_EVAL_HOOKS=true`.

---

## 7. Dispatch Scoring: Surge & Batching

- **Expanding radius:** Searches `3 → 6 → 10 → 15 → 25 km` across retry attempts with capped exponential backoff, excluding riders who already timed out or rejected the order to avoid offer spam.
- **Surge-aware boost:** Computes live `unassigned_ready_orders / max(1, online_riders)`; above `DISPATCH_SURGE_RATIO_THRESHOLD` (`1.2`), bumps search radius up one tier automatically.
- **2-order detour batching (*FoodMatch*-inspired):** Riders carrying 1 order with `capacity >= 2` are evaluated using minimum marginal route detour across feasible pickup-before-dropoff permutations; only eligible if detour `<= DISPATCH_BATCH_MAX_DETOUR_KM` (`3.0 km`). Score = `distance_km + 1.5 * detour_km`.
