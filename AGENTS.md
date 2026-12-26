# Dispatch project instructions

Dispatch is a learning-first distributed food ordering and delivery platform. The developer knows Python and C++ and is studying backend engineering, CS fundamentals, system design, and distributed systems in depth for SDE interviews. Codex assists with implementation and explains important decisions in beginner-friendly, technically precise language. The developer studies and reviews architectural decisions and underlying concepts separately.

## Product vision

- Customer registration and authentication.
- Restaurant onboarding, discovery, and menu management.
- Shopping carts, inventory management, and order placement.
- Simulated payments and refunds, followed by restaurant order acceptance and preparation.
- Delivery agent assignment, real geographical maps, and road-based routing.
- Simulated and actual GPS updates, with real-time order and delivery tracking.
- Distributed caching and rate limiting with Redis, and event-driven processing with Apache Kafka.
- Reliable workflows using idempotency, the transactional outbox, retries, and Saga patterns.
- Horizontal scaling, load balancing, observability, and reproducible benchmarks.

Use realistic fictional restaurants and menus and simulated participants initially. Core functionality must work without commercial restaurant APIs or paid APIs.

## Development principles

- Write simple, clean, concise, idiomatic Python. Use descriptive names, focused functions, straightforward control flow, and comments that explain decisions the code alone cannot convey.
- Reuse code where it removes meaningful duplication. Use helpers, abstractions, and language features when they improve readability or maintainability. Explain useful idioms as needed and maintain professional standards for correctness and security.
- Avoid premature abstractions, unnecessary design patterns, generic repositories, complex dependency injection frameworks, and overengineering.
- Start with a modular monolith and evolve it incrementally.
- Start with synchronous Python, FastAPI, PostgreSQL, and parameterized SQL through Psycopg 3.
- Review the purpose and trade-offs of asynchronous programming, ORMs, Redis, Kafka, and other technologies before introducing them at the appropriate checkpoints.
- Work in small, independently understandable and testable checkpoints. Start testing and basic logging in the first implementation checkpoint.
- Preserve existing working functionality and tests. Keep documentation concise and practical, and prioritize backend engineering over frontend sophistication.
- Report measured benchmark results and make scalability claims only when supported by measurements. Never fabricate results.
- Use the existing Windows development environment. Prefer keeping project files and dependencies on the `E:` drive where practical.

## Code readability and repository layout

- Prioritize code a developer can independently read, debug, and modify. Use descriptive names, focused functions, straightforward type annotations, and early returns when they reduce nesting. Keep concise idioms when they already read clearly.
- Extract helpers when they clarify a distinct step or remove real duplication. Keep shared transactions and infrastructure helpers where they protect correctness. Avoid unnecessary wrappers and remove obsolete code, imports, and dependencies when their callers and purpose have been checked.
- Keep FastAPI startup and router registration in `app/main.py`. Group HTTP handlers in `app/api/`, business logic and its SQL in `app/services/`, Pydantic models in `app/schemas/`, and shared database, Redis, and cache infrastructure in `app/core/`.
- Keep schema and setup under `database/`, automated tests under `tests/`, and benchmark or infrastructure probes under `experiments/`. Store benchmark results in `experiments/results/`. Keep project configuration at the root and use package imports and root-level module commands.
- Use triple-quoted multiline strings for nontrivial SQL. Put major clauses on separate lines, uppercase keywords, name aliases by role, and indent subqueries, conditional updates, and upserts consistently. Keep simple statements on one line when they remain easy to scan, and bind data through parameters.
- Keep transaction boundaries, lock order, validation, timeout handling, and rollback visible. Preserve PostgreSQL operations that enforce invariants atomically. Report correctness issues separately when a checkpoint is limited to refactoring.
- Use short comments, generally one to five words, above important functions or workflow blocks when they help navigation. Give a brief reason when a transaction boundary, lock, or other correctness requirement would be easy to miss. Let descriptive names and code explain routine syntax.
- Update the [architecture guide](docs/ARCHITECTURE.md) when files or execution flows move.
- Before completing each checkpoint, review new and changed code for readability, unnecessary complexity, modularity, SQL formatting, and meaningful comments. Apply this review to backend, infrastructure, experiments, and frontend work as the project grows.

## Roadmap

| Phase | Focus |
| --- | --- |
| 0 | Requirements and system design |
| 1 | Core FastAPI and PostgreSQL application |
| 2 | Ordering, database engineering, and concurrency control |
| 3 | Redis caching, rate limiting, and geospatial indexing |
| 4 | Kafka and asynchronous event-driven processing |
| 5 | Distributed reliability and transactional workflows |
| 6 | Delivery assignment, maps, and real-time tracking |
| 7 | Horizontal scaling, deployment, and load balancing |
| 8 | Observability, performance benchmarking, and failure testing |

## Checkpoint boundaries

- Work only on the checkpoint the developer authorizes. Report the outcome, stop, and wait for instructions before beginning the next checkpoint.
- Leave functional requirements, database schemas, APIs, and detailed system architecture open until the developer supplies or approves the relevant decisions.
- Checkpoint 0.1 covers workspace inspection, tool and Docker engine checks, project documentation, ignore rules, and Git initialization if needed. Installing dependencies, downloading Docker images, starting services, and implementing application code are outside its scope.
