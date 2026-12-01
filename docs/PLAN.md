# Agent Backend — Implementation Plan

A production-grade, framework-free agent backend: clients submit a task, an LLM plans and
calls tools in a durable loop, risky tools pause for human approval, and every step is
persisted, streamed, guarded and observable.

## Folder tree

```
.
├── app/
│   ├── main.py                    # app factory, lifespan, middleware, exception handlers
│   ├── cli.py                     # create-api-key and other admin commands
│   ├── demo.py                    # end-to-end demo client (used by `make demo`)
│   ├── core/
│   │   ├── config.py              # pydantic-settings, price table, limits
│   │   ├── logging.py             # structlog JSON + contextvars + redaction
│   │   ├── security.py            # API key generation / hashing / constant-time compare
│   │   ├── errors.py              # typed AppError hierarchy + error envelope
│   │   ├── metrics.py             # Prometheus collectors and helpers
│   │   └── tracing.py             # OpenTelemetry setup (console / OTLP / none)
│   ├── db/
│   │   ├── base.py                # DeclarativeBase, naming convention, UUID mixin
│   │   ├── session.py             # async engine + sessionmaker + dependencies
│   │   ├── models/                # one module per table
│   │   └── migrations -> alembic/
│   ├── schemas/                   # request/response/event Pydantic models
│   ├── repositories/              # SQL-only data access
│   ├── services/                  # Run/Conversation/Approval/Event/Stream services
│   ├── agent/
│   │   ├── loop.py                # AgentExecutor (planning + tool loop, resumable)
│   │   ├── state.py               # RunStatus + allowed transition graph
│   │   ├── context.py             # context window assembly + rolling summary
│   │   ├── prompts.py             # system prompt + untrusted-content delimiters
│   │   ├── limits.py              # run lock, timeouts, cost helpers
│   │   ├── guardrails/            # input, output, injection, sql_policy, url_policy
│   │   ├── llm/                   # Protocol, Anthropic, OpenAI, Fake, retry
│   │   └── tools/                 # base, registry, sql_query, web_search, fetch_url,
│   │                              # create_ticket
│   ├── api/
│   │   ├── deps.py                # auth, db session, rate limit, pagination
│   │   └── routes/                # runs, conversations, approvals, health, tools
│   └── workers/
│       ├── arq_worker.py          # WorkerSettings, execute_run, resume_run
│       └── cron.py                # approval expiry
├── alembic/                       # env.py + versions/
├── mock_internal_api/             # separate FastAPI ticketing service
├── sample_db/                     # analytics DDL + seed + read-only role
├── scripts/                       # demo helper, wait-for services
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── security/
│   └── e2e/                       # `live` marker, skipped without keys
├── docs/                          # PLAN, DECISIONS, ARCHITECTURE, SECURITY
├── docker-compose.yml
├── Dockerfile
├── Makefile / justfile
├── pyproject.toml
├── .env.example
└── .github/workflows/ci.yml
```

## Data model (PostgreSQL, UUID PKs, tz-aware timestamps)

- `api_keys` — id, name, key_hash (SHA-256), prefix, is_active, created_at, last_used_at.
- `conversations` — id, api_key_id, title, summary, created_at, updated_at.
- `messages` — id, conversation_id, role (user|assistant), content, created_at.
- `runs` — id, conversation_id, api_key_id, status, input, result JSONB, error, model,
  max_steps, token_budget, tokens_in, tokens_out, cost_usd NUMERIC(12,6), started_at,
  finished_at, created_at, cancel_requested, plus internal `idempotency_key` and
  `request_hash` (unique per API key) to make run creation idempotent.
- `run_events` — APPEND ONLY: id, run_id, seq, type, payload JSONB, created_at,
  UNIQUE(run_id, seq). Source of truth for replay, resume and streaming.
- `tool_calls` — id, run_id, step_index, tool_name, arguments JSONB, idempotency_key
  (unique), status, result JSONB, error, started_at, finished_at, duration_ms.
- `approvals` — id, run_id, tool_call_id (unique), status, requested_at, decided_at,
  decided_by_api_key_id, reason, expires_at.

Event types: `run.started`, `llm.request`, `llm.response`, `tool.requested`,
`approval.required`, `approval.decided`, `tool.started`, `tool.succeeded`, `tool.failed`,
`guardrail.triggered`, `run.waiting_approval`, `run.resumed`, `run.succeeded`,
`run.failed`, `run.cancelled`, plus `conversation.summarized` for the rolling summary.

## State machine

```
queued ──> running ──> succeeded
  │           ├──────> failed
  │           ├──────> cancelled
  │           └──────> waiting_approval ──> queued (approve/reject)
  │                              ├──────> cancelled
  │                              └──────> failed (expiry)
  └─────────> running (job pickup)
```

Terminal: `succeeded`, `failed`, `cancelled`. Illegal transitions raise
`InvalidStateTransition` (a typed `AppError`, HTTP 409 at the API edge). Every legal and
illegal pair is unit-tested.

## Key mechanisms

1. **Durable event log.** Every state change writes a `run_events` row in the same
   transaction as the related row update. Redis publication happens *after* commit.
2. **Resume from DB only.** The executor rebuilds messages from conversation history plus
   replayed `llm.response` / `tool.succeeded` events; it finds the last step and any
   unresolved tool call and continues. Tool calls carry
   `sha256(run_id|step_index|tool_name|canonical_json(args))`; a `succeeded` row is reused,
   never re-executed.
3. **Single executor per run.** A Postgres advisory lock is held on a dedicated connection
   for the whole execution; a second worker gets a no-op.
4. **Approval in code.** `risk="write"` requires an approved `approvals` row checked by the
   executor immediately before execution. Rejection is returned to the model as a tool
   result so it can adapt.
5. **Streaming.** SSE subscribes to Redis first, replays DB events after `Last-Event-ID`,
   dedupes by `seq`, keepalives every 15 s, closes on terminal events.
6. **Guardrails.** Input limits/control-char stripping, Redis sliding-window rate limit,
   every tool output wrapped in escaped `<tool_output untrusted="true">` blocks, injection
   heuristics, Pydantic tool-arg validation, SQL/AST policy, SSRF-aware URL fetcher,
   FinalAnswer schema enforcement with retries, secret/PII redaction in logs/events.
7. **Observability.** structlog contextvars, OTel spans (run → step → llm/tool), bounded
   Prometheus metrics.

## Phases (each ends with ruff + format + mypy strict + pytest all green)

1. **Scaffold** — pyproject, tooling, settings, logging, app factory, health, compose/CI
   skeleton, Alembic, `api_keys` model + CLI + auth dependency, auth tests.
2. **Core domain** — all models/migrations, repositories, state machine, event service,
   conversations/runs endpoints, Idempotency-Key, tests.
3. **LLM + loop** — provider protocol, FakeLLM, context assembly, cost/token accounting,
   FinalAnswer validation, ARQ jobs, happy-path and multi-step integration tests.
4. **Tools** — registry, SQL policy/tool, SSRF fetch, web search, mock ticketing API,
   create_ticket, extensive policy unit tests.
5. **Approval/cancel/resume** — pause/decide/expire, cancel, idempotent redelivery,
   advisory locking, crash/resume and concurrency tests.
6. **SSE** — subscribe-then-replay handoff, dedupe, keepalive, terminal close, tests.
7. **Guardrails hardening** — wrapping/detector, rate limiting, redaction, limits,
   25+ payload security corpus asserting hard controls.
8. **Observability** — Prometheus assertions, tracing spans, structured log binding.
9. **Production finish** — real Anthropic/OpenAI clients, non-root multi-stage image,
   full compose, CI gates, demo, README/docs, final DoD verification.

## Ambiguities resolved up front (recorded in docs/DECISIONS.md)

- `runs.idempotency_key` / `request_hash` added to support HTTP run idempotency durably.
- Additional event type `conversation.summarized` for summarisation observability.
- Migrations run via an explicit one-shot `migrate` compose service (not app startup),
  avoiding races between API replicas.
- API key auth also accepts the key as an SSE query parameter only if
  `SSE_ALLOW_QUERY_AUTH=true` (default false; documented).
- Integration tests use testcontainers by default and accept `TEST_DATABASE_URL` /
  `TEST_REDIS_URL` for environments without Docker (CI uses service containers).
