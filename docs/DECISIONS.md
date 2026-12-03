# Design decisions

Each entry: decision, alternatives considered, reason. New decisions are appended as
phases are implemented.

## D1 — Durable event log is the source of truth

**Decision:** every meaningful step appends an immutable `run_events` row with a per-run
monotonic `seq`; resume and SSE replay read the event log, not in-memory state.

**Alternatives:** persist only final messages; use Redis Streams as the log.

**Reason:** PostgreSQL gives transactional consistency with the related rowwrites, survives
Redis loss, and supports tenant-scoped queries. Redis remains a best-effort live fan-out.

## D2 — Sequence allocation by locking the run row

**Decision:** `RunEventRepository.append` locks `runs.id` (`SELECT ... FOR UPDATE`) before
computing `max(seq)+1`.

**Alternatives:** a per-run Postgres sequence, or retry on unique violations.

**Reason:** one short lock per event gives gap-free ordering even when an API request
(cancel) races the executor, and avoids dynamic sequence DDL. The executor also holds a
run-level advisory lock, so contention is negligible.

## D3 — HTTP idempotency stored on `runs`

**Decision:** add internal `runs.api_key_id + idempotency_key` unique constraint and
`request_hash` (the specification's data model omitted these).

**Alternatives:** a separate `idempotency_keys` table; rely on a Redis key.

**Reason:** durable idempotency must survive Redis loss and must be scoped per tenant.
Including the conversation id and resolved limits in the hash means an omitted optional
field still matches the original request. Same key + different body returns **409**
`idempotency_conflict`.

## D4 — Extra event types

**Decision:** in addition to the required event list, use `run.queued`,
`run.cancel_requested` and `conversation.summarized`.

**Alternatives:** overload `run.started` for queueing, or persist no event for those
transitions.

**Reason:** the requirement that every state change is event-logged needs an event for the
initial queued state and for an in-progress cancel request. Summarisation is an LLM call
and must be observable.

## D5 — Cursor pagination

**Decision:** opaque base64 cursors over `(created_at, id)` with keyset comparisons.

**Alternatives:** offset pagination.

**Reason:** stable under concurrent inserts, index-friendly, and avoids duplicate/skipped
rows while an agent appends messages.

## D6 — Tenant isolation returns 404

**Decision:** every run/conversation/approval lookup joins the owning `api_key_id` and
returns 404 when it does not match, even if the row exists for another tenant.

**Reason:** avoids resource-existence leaks. Tests assert this for runs, events and
conversations.

## D7 — Cancel semantics

**Decision:** `cancel_requested` is set immediately. `waiting_approval` runs transition to
`cancelled` synchronously (and pending approvals become `expired`); queued/running runs are
cancelled by the executor between steps/tool calls. Repeating cancel is idempotent (no
duplicate event).

**Alternatives:** `queued -> cancelled` directly (not in the specified state machine), or
force-killing worker coroutines (unsafe).

**Reason:** the specified transition graph does not allow `queued -> cancelled`, and
cooperative cancellation keeps the event log consistent.

## D8 — Migrations run in a one-shot `migrate` service

**Decision:** docker-compose runs `alembic upgrade head` in a dedicated service; API and
worker wait for it. The application does not auto-migrate on startup.

**Alternatives:** run migrations in the API lifespan.

**Reason:** with multiple API replicas, startup migrations race and can deadlock. An
explicit step is observable and fail-fast. The README documents `make migrate`.

## D9 — SSE query auth is opt-in

**Decision:** `Authorization: Bearer` is the only default auth. `?api_key=` is accepted for
SSE only when `SSE_ALLOW_QUERY_AUTH=true` because browser `EventSource` cannot set headers.

**Reason:** query strings leak into access logs/proxies. Defaulting off is safer; curl and
fetch-based clients can send the header.

## D10 — Integration tests: testcontainers, with env fallback

**Decision:** tests start Postgres 16/Redis 7 via testcontainers unless
`TEST_DATABASE_URL`/`TEST_REDIS_URL` are provided. CI uses service containers; the local
fixture fallback also lets contributors run against an existing server.

**Alternatives:** always require Docker locally.

**Reason:** CI is faster and more reliable with service containers; testcontainers remains
the default developer experience and proves the compose images work.

## D11 — `GET /v1/whoami`

**Decision:** add a small identity endpoint beyond the required API list.

**Reason:** it lets clients verify credentials and gives auth tests a protected route
without inventing a fake resource.

## D12 — SQL safety is an AST policy plus a read-only role

**Decision:** `sql_query` parses with `sqlglot` and accepts exactly one read-only
statement (`SELECT`/`UNION`/`INTERSECT`/`EXCEPT`). Writes, DDL, transaction control,
`SELECT ... INTO`, locking clauses, schema-qualified/cross-database tables, and configured
server functions are rejected. A `LIMIT` is injected or lowered to `sql_max_rows`, and the
query runs in a `READ ONLY` transaction with `statement_timeout`. The analytics database
also grants the tool's role `SELECT` only.

**Alternatives:** string matching (`startswith("select")`), a separate SQL parser service,
or relying only on database permissions.

**Reason:** string checks are bypassable with CTEs and comments; database permissions alone
still allow expensive scans and dangerous functions. AST validation and the read-only role
are independent layers, and both are cheap.

## D13 — SSRF defence validates every DNS answer and every redirect hop

**Decision:** `fetch_url` accepts only `http`/`https` on ports 80/443 without embedded
credentials. The hostname is blocked when it is a literal or resolvable address that is
not globally routable, including loopback, private, link-local, multicast, reserved,
IPv6-mapped IPv4 and cloud metadata names. Redirects are followed manually and each hop is
re-validated. Bodies are streamed with a byte cap and a content-type allowlist.

**Alternatives:** a static denylist of hostnames, or trusting the HTTP client's proxy.

**Reason:** DNS can return several addresses and change between checks; validating every
answer and every hop closes the common bypasses. The remaining DNS-rebinding window
between validation and connection is accepted and recorded here rather than silently
ignored.

## D14 — Tool catalogue is static metadata; execution resources are built once

**Decision:** `app/agent/tools/catalog.py` exposes name/description/risk/schema without
opening connections, so `/v1/tools` and metrics do not touch the analytics database or the
ticketing service. `build_tools` constructs the registry, one shared `httpx.AsyncClient`
and the analytics engine in the worker startup, and `shutdown` closes them.

**Alternatives:** instantiate each tool per request, or expose only registry internals.

**Reason:** discovery must be cheap and safe; pooling HTTP connections and the analytics
engine avoids per-call TLS/connection setup while keeping lifecycle ownership explicit.

## D15 — The mock ticketing service is a separate, in-memory app

**Decision:** `mock_internal_api/` is a FastAPI app outside `app/`, authenticated with
`INTERNAL_SERVICE_TOKEN`, using an in-memory store and an `Idempotency-Key` map. The
`create_ticket` tool sends `run_id:tool_call_id` as that key and is marked `risk="write"`
so the executor pauses for human approval.

**Alternatives:** write tickets into the main application database, or make the tool a
no-op in demos.

**Reason:** the write path should be real enough to exercise approval, retries and
idempotency without coupling the agent schema to a mock domain. In-memory state is an
explicit limitation, not a hidden production claim.

## D16 — Sample analytics data is seeded and reset with the container

**Decision:** `sample_db/` contains the schema, deterministic seed data and a `SELECT`-only
role created by the analytics container's init hook. Integration tests load the same SQL
into the test database, preferring `TEST_SAMPLE_DATABASE_URL` and falling back to the main
test database.

**Alternatives:** migrations in the application database, or Python fixtures that create
tables ad hoc.

**Reason:** the SQL tool needs a realistic schema with FKs and constraints, and reusing the
container's DDL keeps demo and test behaviour identical.

## D17 — Approvals are a first-class resource; decisions lock the run first

**Decision:** expose `GET /v1/approvals` (pending by default), `GET /v1/approvals/{id}` and
`POST /v1/approvals/{id}/decision`. A decision locks the owning run before the approval row
(`waiting_approval -> queued`), writes exactly one `approval.decided` event, marks the tool
call `approved`/`rejected`, and enqueues `resume_run`. Repeating the same decision returns
200 without a second event; a conflicting decision returns `approval_already_decided`.
Expired approvals return `approval_expired`. The `expire_approvals` ARQ cron marks overdue
rows expired and fails the run with `approval_expired` when no live approval remains.

**Alternatives:** expose decisions under the run only; let the model retry the tool after a
rejection; expire approvals lazily on read.

**Reason:** reviewers need a tenant-scoped queue, and an explicit decision endpoint is the
only way to safely resume a paused run. Locking the run first matches cancellation's lock
order, so concurrent cancel/decide requests cannot deadlock. Idempotent decisions make
HTTP retries safe, while the cron guarantees a paused run cannot wait forever when no
reviewer acts.

**Concurrency:** the executor still holds the per-run PostgreSQL advisory lock. Duplicate
`resume_run` jobs after a decision are therefore harmless: the second worker becomes a
no-op or observes the durable terminal state.

## D18 — SSE subscribes before replay and falls back to the database

**Decision:** `GET /v1/runs/{id}/stream` returns `text/event-stream`. It authenticates and
checks ownership like every other run endpoint, subscribes to the run's Redis channel, and
then replays `run_events` after `Last-Event-ID` (or from 1). Frames carry `id: <seq>`;
duplicates are suppressed by sequence. A live message whose sequence is ahead of the
delivered sequence triggers a database backfill, and every keepalive timeout also polls the
database. The response closes after a terminal event, on replay of an already-terminal run,
or when the client disconnects.

**Alternatives:** stream straight from Redis; replay first and then subscribe; treat Redis
as the source of truth.

**Reason:** subscribing first closes the gap where an event commits between replay and
subscription. The database remains authoritative, so a lost publication or a Redis outage
degrades to keepalive-paced polling instead of a stalled or incorrect stream. Frames use
the durable per-run sequence rather than an SSE-only counter, so browser reconnects can
resume exactly.

**Operational notes:** set `SSE_KEEPALIVE_SECONDS` below proxy idle timeouts (default 15 s),
disable proxy buffering (`X-Accel-Buffering: no` is sent), and leave
`SSE_ALLOW_QUERY_AUTH` off unless a browser `EventSource` client cannot send headers. The
`agent_sse_connections_active` gauge tracks open streams.

## D19 — Rate limiting is an atomic Redis sliding window per API key

**Decision:** every authenticated request calls `RateLimiter.check` after the API key is
validated. One sorted set per API key stores accepted request timestamps; a Lua script
removes expired members, counts the window and appends the current request atomically.
Requests over `RATE_LIMIT_PER_MINUTE` receive 429 `rate_limited` with `Retry-After`. A
limit of 0 disables the check.

**Alternatives:** fixed-window counters (bursty at boundaries), in-process counters (wrong
with multiple replicas), or limiter middleware before authentication (no tenant key).

**Reason:** the sliding window is accurate without a second Redis round trip and cannot be
raced by concurrent requests. Placing it after authentication keeps per-tenant fairness and
prevents unauthenticated traffic from filling key space.

**Failure mode:** if Redis raises, the limiter logs `rate_limit.redis_unavailable` and
fails open. The API key remains the security boundary; the limiter protects shared capacity
and must not turn a Redis outage into a total API outage.

## D20 — Tool output is escaped, delimited and scanned

**Decision:** `wrap_tool_output` escapes `&`, `<` and `>` in tool content and in tool/call
attributes, then emits exactly one `<tool_output untrusted="true" ...>` block when replaying
`tool.succeeded` / `tool.failed` events into model context. A regex detector records
`guardrail.triggered` (`tool_output_injection` or `user_input_injection`) with stable signal
names and increments `agent_guardrail_triggers_total`; it does not silently rewrite the
model's evidence. Input sanitisation remains the hard control for size and control
characters.

**Alternatives:** trust the system prompt alone, strip suspicious sentences, or refuse any
conversation that mentions instructions.

**Reason:** escaping the delimiter is the property that actually prevents markup breakout;
detection is audit evidence for operators and tests. Flagging user input is useful even
though a user is allowed to discuss prompts, so it is recorded rather than blocked. Tool
content stays raw in the durable event log and is wrapped at context-assembly time, which
keeps replay deterministic and avoids double escaping.

## D21 — Tracing follows the execution hierarchy; metrics labels are allowlisted

**Decision:** every executor run opens an `agent.run` span, each provider call an
`agent.llm` child span (model, provider, tokens, cost, stop reason) and each tool call an
`agent.tool` child span (tool, risk, success, duration). Terminal transitions add
`run_status` and `run_duration_s` to the run span. Prometheus model/tool labels are
normalised against the configured allowlists, so an unknown value becomes `other` instead
of creating unbounded cardinality. Logs use structlog contextvars for `request_id` and
`run_id`, and request middleware clears the context in `finally`.

**Alternatives:** span every database query; use raw model/tool names as metric labels;
log with ad-hoc string interpolation.

**Reason:** the run → step → provider/tool hierarchy is the unit operators debug, while
database spans would mostly add noise and cost. Bounded metric labels keep scrape size and
memory stable under hostile input. Clearing context on every request prevents identifiers
from one request leaking into the next worker task.

**Verification:** integration tests use an in-memory span exporter to assert parent/child
relationships and attributes, compare Prometheus counters before/after a real executor run,
and assert structured logs contain bound request/run identifiers and redacted secrets.

## D22 — Compose runs migrations as a gate; the worker disables the HTTP healthcheck

**Decision:** `docker-compose.yml` adds `migrate`, `api` and `worker` services. `migrate`
runs `alembic upgrade head` once and exits; `api` and `worker` use
`service_completed_successfully` plus PostgreSQL/Redis/mock-API health conditions. The
worker and migrate services disable the image's HTTP healthcheck because they do not serve
`/health/live`; the API keeps it.

**Alternatives:** migrate inside the API lifespan, or give the worker a fake HTTP endpoint.

**Reason:** one-shot migration matches D8, avoids replica races and fails the stack before a
partially migrated API accepts traffic. Disabling an inherited healthcheck that cannot pass
prevents Compose from marking a healthy worker as unhealthy.

## D23 — The demo is an HTTP-only client; dependencies are pinned exactly

**Decision:** `app/demo.py` uses `httpx` only, streams SSE, approves the write tool and
prints the final run summary. It does not import application internals, so it is also a
minimal contract example. `demo/fake_llm_script.json` makes the flow deterministic with the
fake provider. Direct dependencies in `pyproject.toml` are pinned to exact versions that
match `uv.lock`; transitive versions remain locked by `uv.lock`.

**Alternatives:** import the service layer in the demo, or keep version ranges and rely on
the lock file alone.

**Reason:** an HTTP-only demo proves the public API rather than bypassing it, and runs
against both Compose and a local uvicorn. Exact direct pins make the direct dependency set
auditable; the lock file still provides reproducible transitive resolution.

**Verification:** `make demo` (or `python -m app.demo --api-key …`) against the Compose
stack; `tests/e2e/test_end_to_end.py` drives the same API flow with an inline enqueuer; an
opt-in `live` provider smoke test is skipped without `LIVE_LLM_API_KEY`.
