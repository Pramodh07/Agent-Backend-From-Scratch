# Architecture

## Goals

The service runs a language-model agent as a durable, observable backend job:

- a client submits a task and receives a run id immediately;
- an ARQ worker executes the plan/tool loop, persisting every step;
- risky tools pause the run until a human approves or rejects them;
- any replica can resume a crashed run without repeating completed tool calls;
- clients can replay the durable event log or follow it live over SSE;
- every request, run, provider call and tool call is measurable and traceable.

The agent loop, provider adapters and tool calling are implemented directly. There is no
LangChain, LlamaIndex or other agent framework.

## Components

```
             ┌──────────────┐        ┌──────────────────┐
  client ───▶│  FastAPI API │───────▶│ PostgreSQL 16    │
             │  (api)       │        │ runs, events,    │
             │              │        │ tools, approvals │
             └──────┬───────┘        └──────────┬───────┘
                    │ enqueue                   │ durable reads
                    ▼                           │
             ┌──────────────┐                   │
             │ Redis 7      │                   │
             │ ARQ + pubsub │                   │
             └──────┬───────┘                   │
                    │ job                       │
                    ▼                           │
             ┌──────────────┐                   │
             │ ARQ worker   │───────────────────┘
             │ (worker)     │
             └───┬──────┬───┘
                 │      │
       ┌─────────▼─┐  ┌─▼─────────────┐
       │ LLM       │  │ Tools         │
       │ Anthropic │  │ sql_query     │
       │ OpenAI    │  │ fetch_url     │
       │ Fake      │  │ web_search    │
       └───────────┘  │ create_ticket │
                      └───────┬───────┘
                              │
                     ┌────────▼────────┐
                     │ Mock ticketing  │
                     │ service (:8100) │
                     └─────────────────┘
```

`docker-compose.yml` runs `postgres`, `analytics`, `redis`, `mock-api`, a one-shot `migrate`
job, `api` and `worker`. The API and worker share the same image and configuration; the
worker has no public port.

## Data model

| Table | Purpose |
| --- | --- |
| `api_keys` | tenant identity; only a SHA-256 hash and display prefix are stored |
| `conversations` | tenant-owned grouping and rolling summary |
| `messages` | user/assistant transcript, cursor-paginated |
| `runs` | task, status, limits, usage, result, error, idempotency fields |
| `run_events` | append-only per-run log with monotonic `seq`; source of truth |
| `tool_calls` | one row per requested tool call, its arguments, status and result |
| `approvals` | pending/decided/expired review of one write tool call |

Every table has a UUID primary key and timezone-aware timestamps. Tenant isolation is
enforced in every repository query by joining `api_key_id`.

## Request lifecycle

1. `POST /v1/conversations` creates a conversation for the authenticated key.
2. `POST /v1/conversations/{id}/runs` sanitises the input, applies per-request limits,
   creates the run in `queued`, appends `run.queued`, commits, publishes to Redis and
   enqueues `execute_run`. An optional `Idempotency-Key` returns the original run for the
   same key and body, or `409` for a different body.
3. The worker takes the job, acquires a PostgreSQL advisory lock for the run, transitions
   `queued → running`, and enters the loop.
4. Each iteration assembles the context window, calls the provider, persists
   `llm.request`/`llm.response`, then either creates tool calls or persists the final
   answer and transitions to `succeeded`.
5. Tool calls are validated and executed. Read tools run immediately; write tools create an
   approval and transition the run to `waiting_approval`.
6. A reviewer calls `POST /v1/approvals/{id}/decision`. The service locks the run, records
   the decision, writes `approval.decided` and enqueues `resume_run`. The executor continues
   from the pending tool call.
7. Clients read `GET /v1/runs/{id}/events` or stream `GET /v1/runs/{id}/stream` until a
   terminal event.

## Durability and resume

The executor never trusts in-memory state across a job boundary:

- `run_events` is written in the same transaction as the row it describes;
- `tool_calls.idempotency_key` is `sha256(run_id|step_index|tool_name|canonical_json(args))`;
- a `succeeded` tool call is reused, never re-executed;
- the context window is rebuilt from the conversation plus replayed model/tool events;
- one PostgreSQL advisory lock per run prevents two workers from executing concurrently;
- a crash before a terminal event leaves the run `running`, so a retry resumes it.

The ARQ job timeout is deliberately larger than the run wall-clock timeout. A run that
exceeds its budget fails with a typed reason before the job is killed.

## Approvals and cancellation

`waiting_approval` is a first-class state. The approval row has a TTL (`APPROVAL_TTL_HOURS`);
an ARQ cron marks overdue approvals `expired` and fails the run when no live approval
remains. Decisions are idempotent: repeating the same decision returns the current state
without a second event; a conflicting decision returns `approval_already_decided`.

Cancellation sets `cancel_requested` immediately. A run waiting for approval transitions to
`cancelled` synchronously and its pending approvals expire. Queued/running runs are cancelled
cooperatively between provider/tool steps so no coroutine is force-killed.

## Streaming

`GET /v1/runs/{id}/stream` returns `text/event-stream`:

1. authenticate and check run ownership;
2. subscribe to `run:{id}` in Redis **before** replaying, closing the replay/subscribe gap;
3. replay durable events after `Last-Event-ID` (or from the beginning);
4. deduplicate live messages by `seq`, backfilling from PostgreSQL if a sequence is missing;
5. emit keepalives, poll the database on timeout, and close after a terminal event.

`id:` is the durable per-run sequence, so a browser reconnect with `Last-Event-ID` resumes
exactly. Redis is best-effort: if it is unavailable the stream degrades to keepalive-paced
database polling rather than failing.

## Security layers

Detailed rationale is in [SECURITY.md](SECURITY.md). In short:

- API keys are random, stored hashed, compared in constant time and scoped per tenant;
- a Redis sliding-window limiter runs per API key after authentication;
- input length and control characters are validated before persistence;
- tool output is escaped and wrapped as `<tool_output untrusted="true">` in model context;
- prompt-injection signals are recorded as audit events and metrics, not silently rewritten;
- tool arguments are Pydantic-validated and tool output is byte-capped;
- SQL is parsed with `sqlglot`, restricted to one read-only statement and run in a read-only
  transaction with a statement timeout and row cap;
- URL fetches validate every DNS answer and redirect hop, cap bytes and restrict content
  types;
- write tools require an approved approval row checked immediately before execution;
- secrets and optional PII are redacted from structured logs.

## Observability

- **Logs:** structlog JSON with `request_id` and `run_id` contextvars, redaction processor,
  middleware that clears context in `finally`.
- **Traces:** `agent.run` → `agent.llm` / `agent.tool` spans with model, provider, tokens,
  cost, tool, risk, success and duration attributes. Exporter is `console`, `otlp` or `none`.
- **Metrics:** Prometheus counters/histograms for runs, duration, provider requests, tokens,
  cost, tool calls, tool duration, approvals, guardrail triggers and active SSE connections.
  Model/tool labels are normalised against allowlists to bound cardinality.
- **Health:** `/health/live` is process liveness; `/health/ready` checks PostgreSQL and Redis.

## Failure modes

| Failure | Behaviour |
| --- | --- |
| Redis down | rate limiter fails open; SSE falls back to database polling; enqueue fails and the request returns an error |
| Provider 429/5xx | retried with exponential backoff and jitter, then the run fails with `llm_error` |
| Provider timeout | bounded by `LLM_TIMEOUT_S` and retries, then a typed failure |
| Worker crash mid-run | advisory lock is released; a retry resumes from durable state |
| Duplicate job | second worker gets the advisory lock no-op or sees a terminal run |
| Tool timeout | bounded by `TOOL_TIMEOUT_S`; failure is returned to the model |
| Repeated unknown tool | run fails after `UNKNOWN_TOOL_ERROR_LIMIT` |
| Token budget / step cap / wall clock | typed failure before further provider calls |
| Approval expires | run fails with `approval_expired` |
| Client disconnect | SSE generator is cancelled and the active-connection gauge decrements |

## Scaling

The API is stateless apart from connection pools. Scale `api` horizontally behind a load
balancer and `worker` horizontally for throughput; the advisory lock keeps one executor per
run. PostgreSQL is the durable bottleneck; per-run sequence allocation locks only the run
row. Redis holds the queue, pub/sub and rate-limit windows and can be replaced with a
managed instance.

## Testing strategy

- unit tests for state transitions, guardrails, policies, limits, providers and metrics;
- integration tests against real PostgreSQL and Redis for the API, loop, tools, approvals,
  cancel/resume, idempotency, rate limiting, guardrails and SSE;
- an in-memory span exporter and Prometheus registry assertions for observability;
- a security corpus of hostile inputs asserting the hard controls;
- an optional `live` marker for real provider smoke tests, skipped without keys.
