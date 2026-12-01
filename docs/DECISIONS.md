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
