# Tomato — Hyperlocal Food Delivery Backend (Django + ASGI)

[![Python 3.12](https://img.shields.io/badge/Python-3.12-blue.svg)](https://www.python.org/)
[![Django 5.2](https://img.shields.io/badge/Django-5.2%20%2B%20ASGI-092E20.svg)](https://www.djangoproject.com/)
[![OpenAPI 3.0](https://img.shields.io/badge/OpenAPI-3.0%20%2Fdocs-85EA2D.svg)](/docs)

A lean, concurrency-safe backend engine for a single-city food delivery platform (**50,000 orders/day**, **300 orders / 2 min** stress target, **5s** GPS pings, **30s** offer timeouts, **60s** rider offline cutoff).

Built with **Django 5.2 + DRF + ASGI (Uvicorn)**, **PostgreSQL**, **Redis**, **Transactional Outbox**, **atomic fencing-token dispatch**, **coalesced SSE live tracking with 2-leg ETA**, **HMAC-verified idempotent payment webhooks**, and **grounded tool-calling AI support**.

See [ARCHITECTURE.md](ARCHITECTURE.md) for deep-dive module boundaries, DB invariants, locking protocol, and scaling design.

---

## Architecture Diagrams

### 1. High-Level System Architecture

```mermaid
flowchart LR
    subgraph Clients["Clients (REST + SSE)"]
        C["Customer"]
        R["Restaurant"]
        D["Rider (GPS every 5s)"]
        P["Payment Provider"]
    end

    subgraph API["Django 5.2 + DRF + ASGI (Uvicorn)"]
        AUTH["JWT Auth, Roles & Rate Limiter"]
        ORD["Order API & State Machine"]
        PAY["Webhook Verifier (Raw-Body HMAC)"]
        LOC["Location Ingestion"]
        SSE["Async SSE Gateway (Coalesced Buffer)"]
        AI["AI Support (Scoped Read-Only Tools)"]
        DOCS["OpenAPI 3.0 /docs"]
    end

    subgraph Storage["Data Layer (Split Fast vs. Safe)"]
        PG[("PostgreSQL\nOrders, Assignments, Offers,\nOutbox, Webhooks, History")]
        RD[("Redis\nGEO + last_seen ZSET,\nDispatch Queue, Pub/Sub, Rate Limit")]
    end

    W["Async Dispatch Worker\n(Outbox Relay + 30s Expiry +\nNearest / Surge / Batching)"]

    C --> AUTH
    R --> AUTH
    D --> AUTH
    P -->|"X-Signature (HMAC-SHA256)"| PAY

    AUTH --> ORD
    AUTH --> LOC
    AUTH --> SSE
    AUTH --> AI

    ORD -->|"ACID + Outbox"| PG
    PAY -->|"Unique event_id + Amount Check"| PG
    LOC -->|"GEOADD + ZADD pipeline"| RD
    LOC -->|"location + ETA event"| RD

    RD -->|"Queue wake-up"| W
    W -->|"SKIP LOCKED relay & sweep"| PG
    W -->|"GEOSEARCH + 60s filter"| RD
    W -->|"offer_created / rider_assigned"| RD

    RD -->|"1 shared PSUBSCRIBE thread"| SSE
    SSE -->|"Live SSE + keepalive"| C

    AI -->|"Read-only scoped queries"| PG
    AI -->|"Live online/GPS status"| RD
```

> **Zero-dependency local fallback:** When `DATABASE_URL` or `REDIS_URL` are unset, the app automatically falls back to SQLite (WAL mode + write mutex) and thread-safe in-memory GEO/queue/pub-sub/rate-limit stores so local runs and tests work instantly. Production uses full **PostgreSQL** (`FOR UPDATE` / `SKIP LOCKED` / `NOW()`) + **Redis** (`GEO` / `ZSET` / `Pub/Sub`).

---

### 2. Order State Machine & Payment Gate

```mermaid
stateDiagram-v2
    [*] --> PLACED: POST /api/orders (Idempotency-Key)
    PLACED --> ACCEPTED: Restaurant / Admin (requires payment SUCCEEDED)
    ACCEPTED --> READY: Restaurant / Admin (atomic Outbox write)
    READY --> PICKED_UP: Assigned Rider / Admin
    PICKED_UP --> DELIVERED: Assigned Rider / Admin (frees rider capacity)

    PLACED --> CANCELLED: Customer / Restaurant / Admin
    ACCEPTED --> CANCELLED: Customer / Restaurant / Admin
    READY --> CANCELLED: Restaurant / Admin (cancels pending offers & frees rider)

    DELIVERED --> [*]
    CANCELLED --> [*]
```

*Every other jump (e.g., `PLACED -> READY`, `PLACED -> ACCEPTED` before payment, `PICKED_UP -> CANCELLED`, or duplicate transitions) is rejected with `409 Conflict` in the standard error envelope.*

---

### 3. Async Dispatch & Concurrency Safety Flow

```mermaid
sequenceDiagram
    participant Rest as Restaurant
    participant API as Django API
    participant PG as PostgreSQL
    participant W as Dispatch Worker
    participant RD as Redis GEO + Pub/Sub
    participant R1 as Rider 1
    participant R2 as Rider 2
    participant C as Customer (SSE)

    Rest->>API: POST /api/orders/:id/status {status: READY}
    API->>PG: TX: UPDATE status=READY + INSERT OutboxEvent
    API-->>Rest: 200 OK (never blocks on dispatch!)

    W->>PG: Claim OutboxEvent (FOR UPDATE SKIP LOCKED)
    W->>RD: GEOSEARCH online riders (last_seen <= 60s)
    W->>PG: INSERT DispatchOffer (fencing_token++, expires_at=NOW()+30s)
    W->>RD: Publish offer_created
    RD-->>C: SSE event: offer_created

    alt Rider 1 accepts AFTER 30s timeout
        R1->>API: POST /offers/:off1/accept
        API->>PG: TX Lock Rider -> Order -> Offer; expires_at <= NOW()
        API-->>R1: 409 OFFER_EXPIRED (triggers immediate re-dispatch)
    else Two riders race simultaneously
        R1->>API: POST /offers/:off1/accept
        R2->>API: POST /offers/:off2/accept
        API->>PG: TX Lock Rider -> Order -> Offer + OneToOne OrderAssignment
        API-->>R1: 200 ACCEPTED (active_orders_count += 1)
        API-->>R2: 409 ORDER_ALREADY_ASSIGNED
        API->>RD: Publish rider_assigned + 2-leg ETA
        RD-->>C: SSE event: rider_assigned
    end
```

---

### 4. Payment Webhook Verification Pipeline

```mermaid
flowchart LR
    IN["POST /api/payments/webhook"] --> RAW["Read Raw Bytes\n(never re-serialize JSON)"]
    RAW --> HDR["Parse X-Signature\n(t=<unix>, v1=<hex>)"]
    HDR --> TIME{"|now - t| <= 300s?"}
    TIME -- No --> R401A["401 WEBHOOK_REPLAY_EXPIRED"]
    TIME -- Yes --> HMAC{"Constant-time HMAC-SHA256\nmatch?"}
    HMAC -- No --> R401B["401 INVALID_SIGNATURE"]
    HMAC -- Yes --> DUP{"event_id already in\nWebhookEvent?"}
    DUP -- Yes --> OKDUP["200 duplicate\n(no-op)"]
    DUP -- No --> AMT{"amount == order.total\n(Decimal exact)?"}
    AMT -- No --> R400["400 PAYMENT_AMOUNT_MISMATCH"]
    AMT -- Yes --> CAN{"order CANCELLED?"}
    CAN -- Yes --> REF["Save event + mark\nREFUND_REQUIRED"]
    CAN -- No --> PAID["Mark SUCCEEDED +\nunlock ACCEPTED"]
```

---

## Key Engineering & Optimization Highlights

- **Split fast data from safe data:** 5s GPS pings hit **Redis GEO + `last_seen` ZSET** (~120–160 bytes/rider, ~1.5 MB for 10,000 riders, zero Postgres row-lock contention). Orders, payments, offers, and rider capacity stay ACID-safe in **PostgreSQL**.
- **No wasted threads or RAM:** Async **Uvicorn ASGI** serves SSE tracking streams on the event loop (~2–10 KB/connection instead of 1–8 MB OS threads).
- **Single shared Pub/Sub listener:** One background `PSUBSCRIBE` thread per web process fans out updates to all open SSE streams (1 Redis connection total, not 1 per customer).
- **Coalesced SSE backpressure:** Slow mobile clients never bloat RAM — stale intermediate GPS pings are replaced in place (*latest-coordinate-wins*) while status/assignment/terminal events are preserved.
- **No clock skew or ghost workers:** Offer expiration uses **PostgreSQL `NOW()`**, and every dispatch round increments a monotonic **`fencing_token`** rejected by the DB if stale.
- **Deterministic lock ordering:** Accept locks **Rider → Order → Offer** to eliminate deadlocks under heavy bursts.

---

## Requirements, Bonuses & Edge Cases

### Mandatory & Good-to-Have
| Area | Implementation |
|---|---|
| **M1 Auth, roles, errors** | JWT (`customer`, `restaurant`, `rider`, `admin`), strict IDOR & ownership checks, consistent `{ "error": { "code", "message", "details", "request_id" } }`, full OpenAPI 3.0 UI at `/docs` (all 13 endpoints + examples + `ErrorEnvelope`) |
| **M2 State machine & idempotency** | `PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED` + role-scoped `CANCELLED`. `UNIQUE(customer, idempotency_key)` + SHA-256 request hash check (`409` on key reuse with different body) |
| **M3 Rider locations** | Redis GEO + `last_seen` ZSET (60s offline cutoff), out-of-order timestamp rejection, configurable `GPS_MAX_SPEED_MPS` outlier filter, periodic pruning |
| **M4 Async dispatch** | Transactional Outbox + queue worker (`SKIP LOCKED`), 30s timeout, expanding radius (`3 → 6 → 10 → 15 → 25 km`), `OneToOne` `OrderAssignment`, partial unique `PENDING` offer constraint |
| **M5 Live tracking & ETA** | Async SSE stream at `GET /api/orders/:id/track`, 15s `: keepalive`, auto-close on terminal state, 2-leg/1-leg Haversine ETA |
| **M6 Payment webhook** | Raw-body HMAC-SHA256 (`whsec_aiopen_r2_test`), ±300s replay guard, constant-time compare, exact `Decimal` amount check, unique `event_id` idempotency |
| **M7 AI support** | `POST /api/support/ask` runs ownership-scoped read-only tool calls (`get_order_snapshot`, `get_dispatch_audit`, `get_live_tracking`), deterministic ops delay classifier, optional OpenAI/Gemini grounding (temp 0 + status verification) with guaranteed grounded fallback |
| **G1 Race tests** | Multi-threaded integration tests for parallel accept, capacity overflow, concurrent idempotent creation, late accept after timeout, offline skipping, GPS hygiene, SSE, AI support, batching, rate limiting |
| **G2 Load simulator** | `scripts/simulate.py` runs 100 moving riders + 200/300 orders and asserts zero double assignments & zero capacity violations |
| **Bonus (+30)** | **Rate limiting** (`429` + `Retry-After`), ***FoodMatch*-inspired 2-order route-detour batching**, and **surge-aware radius boost** |

### Extra Edge Cases Handled Beyond the Brief
1. Same `Idempotency-Key` reused with a **different body** → `409 IDEMPOTENCY_KEY_CONFLICT` (SHA-256 hash).
2. **Dual-write crash** (`READY` saved, queue push failed) → Transactional Outbox + sweeper recovery.
3. **Ghost worker** waking up after lease expiry → monotonic `fencing_token` check blocks stale writes.
4. **Rider accepts at `30.001s`** before sweeper runs → DB checks `expires_at > NOW()` atomically.
5. **Rider hits capacity** while holding another pending offer → overflow offers are cancelled & re-queued immediately.
6. **Rider goes offline mid-offer** → sweeper drops stale offer early instead of waiting full 30s.
7. **Rider goes offline *after* `PICKED_UP`** → never auto-reassigns food in a bag; flags `RIDER_OFFLINE` for ops & AI support.
8. **Order cancelled while offer is pending** → pending offers auto-cancel so rider cannot accept.
9. **Late payment webhook on a `CANCELLED` order** → recorded safely with `REFUND_REQUIRED` (never resurrects order).
10. **Out-of-order `payment.failed`** after `payment.succeeded` → ignored safely (never downgrades paid order).
11. **Timed-out/rejected rider spam** → excluded from immediate re-offer on the same order.
12. **Out-of-order / teleporting GPS pings** → timestamp guard + configurable `GPS_MAX_SPEED_MPS` (off by default so artificial simulator moves aren't dropped).
13. **IDOR everywhere** — including inside AI support tools (Customer A cannot query Customer B's order).
14. **Zombie / slow SSE clients** → 15s keepalive + coalescing buffer + disconnect/terminal cleanup.
15. **Graceful shutdown (`SIGTERM`)** → stops worker loop cleanly and releases connections.
16. **Eval hook gating** → `POST /api/eval/actors` returns `404` unless `ENABLE_EVAL_HOOKS=true`.

---

## Research Foundation

Key sources translated into practical design choices:
- **Reyes, Erera, Savelsbergh et al. (2018)** — *The Meal Delivery Routing Problem (MDRP)*: rolling-horizon assignment & courier capacity modeling.
- **Ulmer, Thomas, Campbell, Woyak (2021)** — *The Restaurant Meal Delivery Problem* (*Transportation Science*): *Anticipatory Customer Assignment* — committing riders on `READY` prevents idle restaurant waits and unlocks bundling.
- **Joshi et al. (ICDE / arXiv:2008.12905)** — *FoodMatch*: route-detour scoring for 2-order batching.
- **DoorDash, Swiggy, Zomato & Grab engineering blogs:** decoupling ephemeral location indexing from ACID assignment state, spatial grid partitioning, and push-based tracking over polling.
- **Geospatial index choice:** Native **Redis GEO** chosen over Uber H3 / Google S2 C-modules for zero extra dependencies and ~1.5 MB RAM at 10k riders.
- **Outbox & locking patterns:** PostgreSQL `FOR UPDATE SKIP LOCKED`, Transactional Outbox, leases + fencing tokens.

---

## Exact API Contract & Test Hooks

| Method & Path | Purpose |
|---|---|
| `POST /api/eval/actors` | Seed riders, restaurants, customers with JWTs (enabled by `ENABLE_EVAL_HOOKS=true`) |
| `POST /api/orders` | Create order (requires `Idempotency-Key` header) |
| `GET /api/orders/:id` | Get order (`id`, `status`, `total`, `eta_seconds`, `delay_reason`, etc.) |
| `POST /api/orders/:id/status` | Transition state (strict state machine + payment gate + transactional outbox) |
| `GET /api/orders/:id/track` | Live SSE stream (`Authorization: Bearer <jwt>` or `?token=<jwt>`) |
| `POST /api/riders/:id/location` | Rider GPS ping (5s interval) |
| `GET /api/riders/:id/offers` | Returns `{"offers": [{"offer_id", "order_id", ...}]}` |
| `POST /api/riders/:id/offers/:offerId/accept` | Atomic, lock-safe offer accept |
| `POST /api/riders/:id/offers/:offerId/reject` | Decline offer and immediately re-dispatch |
| `POST /api/payments/webhook` | Signed webhook (`X-Signature: t=<unix>,v1=<hex>`, secret `whsec_aiopen_r2_test`) |
| `POST /api/support/ask` | Grounded AI support + ops delay classification |
| `GET /docs` | Interactive OpenAPI 3.0 / Swagger UI (all 13 endpoints + examples) |
| `GET /api/schema?format=json` | Raw OpenAPI 3.0 schema |
| `GET /health` & `GET /ready` | Liveness and readiness probes |

---

## Running Locally

```powershell
# 1. Setup
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
python manage.py migrate

# 2. Run API + embedded async dispatch worker (single terminal)
$env:ENABLE_EVAL_HOOKS = "true"
$env:PAYMENT_WEBHOOK_SECRET = "whsec_aiopen_r2_test"
$env:START_DISPATCH_WORKER_IN_PROCESS = "true"
uvicorn tomato.asgi:application --host 127.0.0.1 --port 8000
```

Or run API and worker separately (production-style):
```powershell
# Terminal 1
uvicorn tomato.asgi:application --host 0.0.0.0 --port 8000

# Terminal 2
python manage.py run_dispatch_worker
```

Full **PostgreSQL 16 + Redis 7 + API + Worker** stack via Docker Compose:
```bash
docker compose up --build
```

### Tests & Load Simulator
```powershell
# Unit, integration, SSE & multi-threaded race tests
python manage.py test delivery.tests -v 2

# Load simulator (200 orders, 100 moving riders)
python scripts/simulate.py --url http://127.0.0.1:8000 --riders 100 --orders 200 --duration 20

# Exact evaluation stress profile (300 orders in 2 minutes)
python scripts/simulate.py --url http://127.0.0.1:8000 --riders 100 --orders 300 --duration 120
```

### Verification Snapshot
- `python manage.py check` → **0 issues**
- `python manage.py test delivery.tests -v 2` → **12/12 passed in 0.441s** (including parallel accept race, capacity overflow race, concurrent idempotency race, webhook forgery/replay/amount/late-on-cancel, SSE live stream + cleanup, AI support grounding & IDOR, batching, rate limiting, and OpenAPI schema assertions)
- Live Uvicorn + simulator (`50 riders, cap=2, 100 orders`) → **100/100 created, paid, ready, accepted, picked up & delivered**, **451/451 GPS pings OK**, **0 double assignments**, **0 capacity violations**, **0 errors**

---

## Deployment Checklist (Railway / Render)

1. Push to a **public GitHub repo** created after the brief unlocks.
2. Deploy via [Dockerfile](Dockerfile) (or [Procfile](Procfile)) with **PostgreSQL** and **Redis** attached.
3. Configure environment variables (see [.env.example](.env.example)):
   - `ENABLE_EVAL_HOOKS=true`
   - `PAYMENT_WEBHOOK_SECRET=whsec_aiopen_r2_test`
   - `DJANGO_SECRET_KEY=<strong-random-secret>`
   - `JWT_SECRET=<strong-random-secret>`
   - `DATABASE_URL=<postgres-url>`
   - `REDIS_URL=<redis-url>`
   - `START_DISPATCH_WORKER_IN_PROCESS=true` (single-service deploy) or `false` (separate `run_dispatch_worker` service)
   - `OPENAI_API_KEY` or `GEMINI_API_KEY` *(optional — deterministic grounded tool-call responder works without a key)*
4. Confirm `GET /ready` returns `database: ok`, `redis: ok`, and `GET /docs` loads cleanly.

---

## Walkthrough Q&A

1. **How do you prevent double assignment?**
   Every accept runs inside an atomic DB transaction locking **`Rider → Order → Offer`** in deterministic order (deadlock-free). We check `assigned_rider_id IS NULL`, `offer.fencing_token >= order.fencing_token`, and `active_orders_count < capacity`, backed by a hard `OneToOneField` (`OrderAssignment`) and a partial unique constraint allowing only one `PENDING` offer per order.
2. **What happens when a rider accepts after the 30-second timeout?**
   Expiration is enforced at DB write time using PostgreSQL `NOW()` (`offer.expires_at > now`) inside the accept transaction — never trusting a background timer alone. Late accepts get `409 Conflict (OFFER_EXPIRED)` and immediately wake dispatch for the next rider.
3. **How do location writes scale?**
   5s pings write to **Redis GEO + a `last_seen` sorted set** in one pipeline (~120–160 bytes/rider, 100k+ writes/sec per core, zero Postgres lock contention). Riders silent >60s are filtered out on `GEOSEARCH` and pruned periodically. One shared Redis `PSUBSCRIBE` thread fans out updates to bounded, coalesced SSE streams.

---

## Engineering Iteration Log

| Stage | What Happened | Resolution |
|---|---|---|
| 1. Problem Framing | Mapped M1–M7, G1–G2, exact test hooks, and 3 walkthrough questions | Locked core priorities: dispatch safety, state machine/idempotency, live tracking & ETA |
| 2. Research & Optimization | Evaluated MDRP, ACA, *FoodMatch*, DoorDash/Swiggy/Grab, Redis GEO vs H3/S2, Outbox, Fencing Tokens, SSE backpressure | Split fast GPS state (Redis GEO) from safe order state (PostgreSQL); skipped Kafka/microservices |
| 3. Implementation | Built modular Django 5.2 + ASGI app with Postgres/Redis + local fallbacks | Completed `tomato/`, `core/`, `delivery/`, Docker & deployment configs |
| 4. Test Run #1 | `drf-spectacular` skipped `APIView` endpoints without `responses=`; offline simulation triggered out-of-order timestamp guard; shared-cache SQLite test hit lock contention | Added typed OpenAPI response hints + `core/openapi.py` (all 13 endpoints incl. SSE `/track`); added `set_rider_last_seen_ts` test helper; guarded SQLite pre-check read |
| 5. Test Run #2 | Caught real runtime bug in SSE hub: `TypeError: unhashable type: '_CoalescingSubscriber'` | Changed to `@dataclass(eq=False)` → **12/12 tests green in 0.441s** |
| 6. Live Simulator | Sandbox proxy returned `400 Direct IP access is not allowed` to `httpx` | Set `trust_env=False` in simulator client → **100/100 delivered, 451 pings OK, 0 errors** |
| 7. API Docs Polish | Raw async SSE endpoint `/api/orders/{order_id}/track` wasn't auto-listed in `/docs` | Added `enrich_openapi_schema` hook with SSE frames, `ErrorEnvelope`, and concrete JSON examples across all 13 endpoints |

> For transparent details on AI assistance during development, see [AI_USAGE_LOG.md](AI_USAGE_LOG.md).
