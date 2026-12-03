# Agent Backend

A production-grade, crash-resumable LLM agent backend built without an agent framework.
Clients submit a task; an LLM plans and calls tools in a durable loop; risky tools pause for
human approval; and every step is persisted, streamed, guarded and observable.

The project is intentionally opinionated about the parts that are hard to get right in
production: durable state, resumability, approval gating, tenant isolation, prompt-injection
containment and bounded observability.

> **New here — human or AI?** Read [CONTEXT.md](CONTEXT.md) first. It is a single-file
> handoff summary (architecture, invariants, runbook, test setup and current state) so you
> can orient without scanning the whole repository.

## What is implemented

- **Durable event log.** Every state change writes an immutable `run_events` row in the same
  transaction as the related row update. Resume and SSE replay read the log, not memory.
- **Crash-resumable loop.** A PostgreSQL advisory lock allows one executor per run. Context
  is rebuilt from the transcript and replayed events; completed tool calls are reused by a
  canonical idempotency key and never re-executed.
- **Native tool calling.** Anthropic Messages and OpenAI Chat Completions clients are
  implemented with `httpx` (no SDK, no LangChain). A deterministic fake provider powers tests
  and the offline demo.
- **Human approval.** `create_ticket` is a real write-risk tool. The run pauses in
  `waiting_approval`, a reviewer approves/rejects, and the executor resumes from the pending
  call. Approvals expire via an ARQ cron.
- **SSE streaming.** Subscribe-then-replay closes the race, deduplicates by durable
  sequence, backfills gaps from PostgreSQL, sends keepalives and falls back to database
  polling when Redis is unavailable.
- **Guardrails.** Input limits and control-character stripping, per-key Redis sliding-window
  rate limiting, escaped `<tool_output untrusted>` model context, injection detection with
  audit events, Pydantic tool-argument validation, AST-based SQL policy, SSRF-aware URL
  fetching, secret/PII redaction and byte/row/timeout caps.
- **Observability.** structlog JSON with request/run context, OpenTelemetry spans for run →
  provider/tool, bounded Prometheus metrics, health/readiness and a metrics endpoint.
- **Production packaging.** Multi-stage non-root Docker image, full Compose stack, Alembic
  migrations, pinned dependencies, pre-commit and GitHub Actions with a coverage gate.

## Stack

Python 3.12 · FastAPI · Pydantic v2 · PostgreSQL 16 · SQLAlchemy 2 async · asyncpg ·
Alembic · Redis 7 · ARQ · structlog · prometheus-client · OpenTelemetry · sqlglot · httpx ·
pytest/testcontainers · ruff · mypy strict · Docker · GitHub Actions.

## Quickstart (Docker)

Prerequisites: Docker with Compose v2. No Python installation is required for the stack.

```bash
cp .env.example .env       # development values only; replace secrets for anything shared
docker compose up --build -d
docker compose ps          # wait until api, worker, postgres, redis, analytics are healthy
```

Create an API key (printed once) and run the demo:

```bash
docker compose exec api python -m app.cli create-api-key --name demo
export DEMO_API_KEY=sk_live_...        # copy the printed key
python -m app.demo --api-key "$DEMO_API_KEY"
# or: make demo   (creates a key automatically and uses the packaged fake LLM script)
```

The demo submits a run that searches the web, asks for approval to create a ticket,
approves it automatically (unless `--no-auto-approve`), and prints the streamed events and
the final answer. Open <http://localhost:8000/docs> for the interactive API.

Stop the stack with `docker compose down`; add `-v` to remove volumes.

### Compose services

| Service | Role |
| --- | --- |
| `postgres` | application database |
| `analytics` | separate read-only analytics database with seeded `customers`, `orders`, `products` |
| `redis` | ARQ queue, pub/sub and rate-limit windows |
| `mock-api` | in-memory ticketing service used by `create_ticket` |
| `migrate` | one-shot `alembic upgrade head`; API and worker wait for it |
| `api` | FastAPI on port 8000 |
| `worker` | ARQ worker executing and resuming runs |

Required Compose variables are `POSTGRES_PASSWORD`, `ANALYTICS_SUPERUSER_PASSWORD`,
`ANALYTICS_DB_PASSWORD` and `INTERNAL_SERVICE_TOKEN`. `.env.example` contains development
values; never commit a real `.env`. Use URL-safe passwords (or percent-encode reserved
characters) because the database password is embedded in `DATABASE_URL`.

## Local development

Prerequisites: Python 3.12 and [uv](https://docs.astral.sh/uv/), plus PostgreSQL 16 and
Redis 7 (or run just those two with Docker).

```bash
uv sync
cp .env.example .env

# Point these at your local services:
export DATABASE_URL=postgresql+asyncpg://agent:agent_dev_password@localhost:5432/agent  # pragma: allowlist secret
export SAMPLE_DATABASE_URL=postgresql+asyncpg://analytics_ro:analytics_dev_password@localhost:5433/analytics  # pragma: allowlist secret
export REDIS_URL=redis://localhost:6379/0

uv run alembic upgrade head
uv run python -m app.cli create-api-key --name local-dev
uv run uvicorn app.main:app --reload
# in a second terminal:
uv run arq app.workers.arq_worker.WorkerSettings
```

`FAKE_LLM_SCRIPT=demo/fake_llm_script.json` keeps local runs deterministic and offline. To
use a real provider, set `LLM_PROVIDER=anthropic` or `openai`, the matching API key, and a
model present in the price table (or add your own price).

### Useful commands

```bash
make install       # uv sync
make format        # ruff format
make lint          # ruff check + format check
make typecheck     # mypy --strict app
make test          # pytest, excluding live provider tests
make test-cov      # coverage with the 80% gate
make check         # lint + typecheck + test
make migrate       # alembic upgrade head
make api-key       # create a key (API_KEY_NAME=demo)
make up / down     # Docker Compose stack
make demo          # HTTP demo against the running stack
```

On PowerShell, run the underlying commands directly, for example
`uv run pytest -m "not live"`.

## API at a glance

All `/v1` routes require `Authorization: Bearer <api-key>`. See [docs/API.md](docs/API.md)
for request/response examples and error codes.

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/v1/conversations` | create a conversation |
| GET | `/v1/conversations` | cursor-paginated list |
| GET | `/v1/conversations/{id}` | conversation + messages |
| POST | `/v1/conversations/{id}/runs` | submit a run (`Idempotency-Key` supported) |
| GET | `/v1/runs/{id}` | run status, usage and result |
| GET | `/v1/runs/{id}/events` | durable event replay (`after_seq`) |
| GET | `/v1/runs/{id}/stream` | SSE live stream (`Last-Event-ID`) |
| POST | `/v1/runs/{id}/cancel` | cooperative cancel |
| GET | `/v1/approvals` | pending/all approvals |
| GET | `/v1/approvals/{id}` | one approval |
| POST | `/v1/approvals/{id}/decision` | approve or reject |
| GET | `/v1/tools` | static tool catalogue |
| GET | `/v1/whoami` | authenticated identity |
| GET | `/health/live`, `/health/ready`, `/metrics` | operations |

Run states:

```
queued ──▶ running ──▶ succeeded
  │           ├──────▶ failed
  │           ├──────▶ cancelled
  │           └──────▶ waiting_approval ──▶ queued (approve/reject)
  │                              ├──────▶ cancelled
  │                              └──────▶ failed (expiry)
  └──────────▶ running (worker pickup)
```

## Configuration

Everything is environment-driven through `pydantic-settings`; see `.env.example` for the
full list. Settings that matter most:

| Variable | Default | Notes |
| --- | --- | --- |
| `DATABASE_URL`, `SAMPLE_DATABASE_URL`, `REDIS_URL` | required | PostgreSQL (asyncpg) and Redis |
| `INTERNAL_SERVICE_TOKEN` | required | shared secret for the mock ticketing service |
| `LLM_PROVIDER` | `fake` | `fake`, `anthropic` or `openai` |
| `LLM_MODEL` | `fake-model` | price lookup uses this name |
| `MAX_INPUT_CHARS` | `8000` | request input cap |
| `RATE_LIMIT_PER_MINUTE` | `60` | per API key; `0` disables |
| `MAX_STEPS_HARD_CAP` | `25` | cannot be configured above 25 |
| `TOKEN_BUDGET_DEFAULT` | `50000` | per-run token budget |
| `RUN_WALL_CLOCK_TIMEOUT_S` | `300` | cooperative run deadline |
| `TOOL_TIMEOUT_S` | `15` | per tool call |
| `MAX_TOOL_OUTPUT_BYTES` | `32768` | truncation before persistence |
| `APPROVAL_TTL_HOURS` | `24` | approval expiry |
| `SSE_KEEPALIVE_SECONDS` | `15` | keepalive and DB polling cadence |
| `OTEL_EXPORTER` | `console` | `console`, `otlp` or `none` |
| `METRICS_ENABLED` | `true` | `/metrics` returns 404 when false |
| `SSE_ALLOW_QUERY_AUTH` | `false` | opt-in `?api_key=` for browser EventSource |

Settings validate cross-field constraints at startup: a real provider requires its key, the
step default cannot exceed the hard cap, URL fetch bodies cannot exceed 10 MB, and keepalive
cannot be below 50 ms.

## Guardrails and security

The detailed threat model is in [docs/SECURITY.md](docs/SECURITY.md). Highlights:

- API keys are stored as SHA-256 hashes and compared in constant time.
- Tenant lookups return 404 for another tenant's resource.
- Per-key rate limiting uses an atomic Redis sliding window and fails open on Redis errors.
- Tool output is escaped and wrapped in exactly one `<tool_output untrusted="true">` block
  before it reaches the model; breakout attempts cannot close the block.
- Prompt-injection signals are recorded as `guardrail.triggered` events and metrics.
- SQL is parsed with `sqlglot`, restricted to one read-only statement, capped, executed in a
  read-only transaction and backed by a `SELECT`-only database role.
- `fetch_url` validates every DNS answer and redirect hop, blocks private/link-local/metadata
  addresses, caps bytes and restricts content types.
- Write tools require an approved approval row checked immediately before execution.
- Secrets and optional PII are redacted from structured logs.

## Observability

- **Logs:** JSON via structlog, with `request_id` and `run_id` bound per request/run and a
  redaction processor.
- **Traces:** `agent.run` → `agent.llm` and `agent.tool` spans, exported to console or OTLP.
- **Metrics:** `agent_runs_total`, `agent_run_duration_seconds`,
  `agent_llm_requests_total`, `agent_llm_tokens_total`, `agent_llm_cost_usd_total`,
  `agent_tool_calls_total`, `agent_tool_duration_seconds`, `agent_approvals_total`,
  `agent_guardrail_triggers_total`, `agent_sse_connections_active`.
- **Health:** `/health/live` is process liveness; `/health/ready` checks PostgreSQL and
  Redis.

Model and tool labels are normalised against configured allowlists so hostile input cannot
create unbounded metric cardinality.

## Testing and quality

```bash
make check
make test-cov
```

CI runs ruff, `ruff format --check`, `mypy --strict app`, the test suite against PostgreSQL
16 and Redis 7 service containers with `--cov-fail-under=80`, and a Docker image build.
Pre-commit adds whitespace/EOF/YAML/private-key checks, ruff, mypy and `detect-secrets`.

Test suites:

- `tests/unit` — state machine, guardrails, SQL/URL policy, limits, providers, metrics,
  pagination, redaction, logging and tracing.
- `tests/integration` — real PostgreSQL/Redis for the API, agent loop, tools, approvals,
  cancel/resume, idempotency races, rate limiting, guardrails and SSE.
- `tests/security` — a 30-payload hostile corpus asserting the hard controls and a benign
  corpus guarding against false positives.
- `tests/e2e` — an in-process full flow and an opt-in `live` provider smoke test (skipped
  without `LIVE_LLM_API_KEY`).

Integration tests use `TEST_DATABASE_URL`/`TEST_REDIS_URL` when provided, otherwise
testcontainers, otherwise skip with a clear message.

## Project layout

```
app/
  main.py              app factory, lifespan, middleware, error handlers
  cli.py               create-api-key
  demo.py              HTTP-only end-to-end demo client
  core/                config, logging, security, errors, metrics, tracing
  db/                  base, session, models
  repositories/        SQL-only data access
  services/            runs, conversations, approvals, events, stream, rate limit
  agent/
    loop.py            resumable executor
    context.py         context window and event replay
    state.py           status transition graph
    guardrails/        input, output, tool output, SQL, URL policies
    llm/               protocol, fake, Anthropic, OpenAI, retry
    tools/             sql_query, fetch_url, web_search, create_ticket
  api/                 dependencies and routes
  workers/             ARQ worker and expiry cron
alembic/               migrations
mock_internal_api/     in-memory ticketing service
sample_db/             analytics DDL, seed and read-only role
demo/                  deterministic fake LLM script
scripts/               demo and wait-for helpers
docs/                  architecture, security, API, decisions, plan
```

## Design notes

Non-obvious decisions and alternatives are recorded in
[docs/DECISIONS.md](docs/DECISIONS.md), including durable idempotency, cursor pagination,
tenant 404s, cancel semantics, one-shot migrations, SSE query-auth opt-in, the SQL/SSRF
policies, approval locking order, subscribe-then-replay streaming, rate-limit fail-open,
untrusted output isolation and tracing/metrics design.

## Limitations

- The ticketing service is an in-memory mock. It exercises the real approval/idempotency
  path but is not a durable system of record.
- Prompt-injection detection is heuristic defence in depth; approvals and least privilege are
  the hard controls.
- A DNS-rebinding window remains between `fetch_url` validation and connection. Add egress
  firewall rules or a filtering proxy for untrusted networks.
- There is no per-endpoint RBAC; every active key can use every endpoint within its tenant.
- Request bodies rely on field-level limits; put an explicit body-size cap at the edge proxy.

## License

No license file is included; treat the repository as all rights reserved unless the owner
adds one.
