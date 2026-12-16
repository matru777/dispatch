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

- Prioritize code a developer can independently read, debug, and modify. Prefer clear multiline control flow, descriptive names, focused functions, and useful type annotations. Extract helpers when they clarify a distinct step or remove real duplication.
- Keep FastAPI startup and router registration in `app/main.py`. Group HTTP handlers in `app/api/`, business logic and its SQL in `app/services/`, Pydantic models in `app/schemas/`, and shared database, Redis, and cache infrastructure in `app/core/`.
- Keep schema and setup under `database/`, automated tests under `tests/`, and benchmark or infrastructure probes under `experiments/`. Store benchmark results in `experiments/results/`. Keep project configuration at the root and use package imports and root-level module commands.
- Format parameterized SQL so predicates and updates are easy to scan. Keep transaction boundaries, lock order, validation, timeout handling, and rollback behavior visible when refactoring.
- Use short comments, generally one to five words, to identify meaningful workflow blocks. Add a brief explanation when the reason for a transaction boundary, lock, or other correctness requirement would be easy to miss. Let descriptive names and code explain routine syntax.
- Update the [codebase guide](docs/CODEBASE_GUIDE.md) when files or execution flows move.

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
