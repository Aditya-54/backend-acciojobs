# AI Usage Log

This document transparently describes how AI assistance was used during the development of the **Tomato** backend.

## 1. Division of Work

### Author's Contributions

- Defined the project scope, problem breakdown, architecture, priorities, and implementation direction.
- Selected the technology stack: **Django 5.2 + DRF + ASGI, PostgreSQL, Redis, and SSE**.
- Designed and implemented the backend components, APIs, business logic, and supporting infrastructure.
- Implemented core functionality covering authentication, order creation, order state management, dispatch, rider assignment, live tracking, and ETA-related workflows.
- Implemented reliability and concurrency mechanisms, including idempotency, database transactions, locking, and transactional outbox processing.
- Built supporting features such as rate limiting, two-order route-detour batching, surge-aware radius expansion, and AI-assisted support functionality.
- Handled debugging, integration, and implementation-level decisions throughout development.
- Reviewed and evaluated technical approaches, edge cases, and trade-offs to ensure they aligned with the project's requirements.

### AI Assistance Used

AI was primarily used as a research, learning, and documentation assistant, with limited assistance during testing.

- **Research:** Helped synthesize academic papers (MDRP, ACA, and FoodMatch), engineering articles, and industry approaches from DoorDash, Swiggy, Zomato, and Grab.
- **Technical Research:** Assisted in comparing geospatial indexing approaches, including Redis GEO, H3, and S2, and understanding their trade-offs and use cases.
- **Documentation:** Helped structure API documentation, OpenAPI 3.0 specifications, Swagger examples, error response schemas, and SSE endpoint documentation.
- **Learning and Technical Discussions:** Helped explain backend concepts, architectural decisions, concurrency mechanisms, and system design topics, progressing from introductory explanations to more technical discussions.
- **Testing Assistance:** Provided limited help interpreting test failures, discussing potential edge cases, and reviewing test scenarios.

AI suggestions were treated as references. The author made the implementation decisions and was responsible for integrating, reviewing, and verifying the resulting code.

## 2. Learning Process: From Layman Explanations to Technical Understanding

A significant part of AI usage involved understanding unfamiliar backend concepts before examining their implementation in the project.

Discussions generally followed a progressive learning approach:

1. **Layman Explanation:** First understand what a component does through simple, relatable examples.
2. **Technical Explanation:** Move on to the underlying mechanisms, terminology, protocols, and implementation details.
3. **Architectural Context:** Understand why a particular technology or design pattern was chosen and how it interacts with other components.
4. **Practical Application:** Relate the concepts to the Tomato backend, including relevant design trade-offs and edge cases.

Topics discussed through this approach included:

- Django, Django REST Framework (DRF), and ASGI.
- HTTP, API routing, request-response cycles, and WebSockets versus Server-Sent Events (SSE).
- Object-Relational Mapping (ORM) and database transactions.
- PostgreSQL row-level locking and concurrency control.
- Redis, geospatial indexing, caching, and Lua scripting.
- Idempotency, state machines, transactional outbox patterns, and distributed-system reliability.
- Asynchronous processing, worker architecture, and real-time location updates.

The goal was to understand not only what each technology does, but also why it is used and how it fits into the overall system.

## 3. Testing and Verification

AI assistance was used to a limited extent during testing and debugging discussions. This included:

- Interpreting test failures and discussing their possible causes.
- Discussing concurrency-related edge cases.
- Reviewing test scenarios for order creation, dispatch, rider assignment, and live tracking.
- Understanding test and load-simulation results.

Testing and verification were carried out as part of the project development process. AI suggestions were reviewed rather than accepted without evaluation.
