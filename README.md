# Agent Backend

Production-grade, crash-resumable LLM agent backend built with Python and FastAPI.

Submit a task through HTTP, execute it asynchronously, call guarded tools, require human approval for writes, stream every state change, and resume safely after failures. The implementation intentionally avoids agent frameworks; the agent loop, provider adapters, and tool execution are explicit application code.

> New to the repository? Start with [CONTEXT.md](CONTEXT.md), then follow [Architecture](docs/ARCHITECTURE.md), [API reference](docs/API.md), and [Security](docs/SECURITY.md).

## Table of contents

- [Why this project](#why-this-project)
- [Key capabilities](#key-capabilities)
- [Architecture](#architecture)
- [Request lifecycle](#request-lifecycle)
- [Quick start](#quick-start)
- [Integrating with another application](#integrating-with-another-application)
- [Configuration](#configuration)
- [Project structure](#project-structure)
- [Development](#development)
- [Testing and quality](#testing-and-quality)
- [Deployment](#deployment)
- [Observability](#observability)
- [Security](#security)
- [Known limitations](#known-limitations)
- [Documentation](#documentation)

## Why this project

LLM prototypes often lose state, repeat tool calls after retries, mix untrusted tool output into prompts, and have no approval boundary for writes. This project provides the backend primitives needed to operate an agent reliably:

- durable PostgreSQL state instead of process memory;
- resumable workers instead of fire-and-forget tasks;
- idempotent tool execution instead of accidental duplicate writes;
- approval gates for write-risk operations;
- SSE and event replay instead of polling opaque progress;
- bounded metrics and structured, redacted logs;
- isolated tenants and defense-in-depth guardrails.

## Key capabilities

| Area | Implementation |
| --- | --- |
| API | FastAPI, Pydantic v2, async HTTP, cursor pagination |
| Runtime | Python 3.12 and `asyncio` |
| Persistence | PostgreSQL 16, SQLAlchemy 2 async, asyncpg, Alembic |
| Queue | Redis 7 and ARQ |
| LLMs | Direct Anthropic Messages and OpenAI Chat Completions clients |
| Offline mode | Deterministic fake provider with JSON scripts |
| Tools | Analytics SQL, URL fetch, web search, approval-gated ticket creation |
| Durability | Immutable run events and per-run monotonic sequences |
| Resume | PostgreSQL advisory locks and canonical tool idempotency keys |
| Approvals | Pending, approved, rejected, and expired approval lifecycle |
| Streaming | Server-sent events with replay, deduplication, and reconnect support |
| Security | API-key hashing, tenant isolation, SSRF/SQL policies, prompt isolation |
| Operations | Health checks, OpenTelemetry, Prometheus metrics, structured logs |
| Packaging | Docker, Docker Compose, GitHub Actions, pre-commit |

## Architecture

```mermaid
flowchart LR
    User[Client application] -->|REST / SSE| API[FastAPI API]
    API -->|Authenticate and validate| Auth[API-key and tenant checks]
    API -->|Read and append state| PG[(PostgreSQL 16)]
    API -->|Enqueue run| Redis[(Redis 7)]
    Redis -->|ARQ job| Worker[ARQ worker]
    Worker -->|Acquire advisory lock| PG
    Worker -->|Chat completion| LLM[LLM provider]
    Worker -->|Read tools| Tools[SQL / URL / Search]
    Worker -->|Write tool| Approval[Approval workflow]
    Approval -->|Approve or reject| Worker
    PG -->|Durable events| API
    Redis -->|Pub/sub and polling fallback| API
```

### Containers

| Container | Responsibility |
| --- | --- |
| `postgres` | Durable application database |
| `analytics` | Separate read-only analytics database |
| `redis` | Queue, pub/sub, and rate-limit windows |
| `mock-api` | In-memory demonstration ticketing service |
| `migrate` | One-shot Alembic migration job |
| `api` | FastAPI HTTP and SSE service |
| `worker` | ARQ agent executor and approval-expiry worker |

The API and worker share application code and configuration. The worker does not expose an HTTP port.

### Core data model

```mermaid
erDiagram
    API_KEYS ||--o{ CONVERSATIONS : owns
    CONVERSATIONS ||--o{ MESSAGES : contains
    CONVERSATIONS ||--o{ RUNS : has
    RUNS ||--o{ RUN_EVENTS : records
    RUNS ||--o{ TOOL_CALLS : invokes
    TOOL_CALLS ||--o| APPROVALS : may_require

    API_KEYS {
        uuid id PK
        text name
        text key_hash
    }
    CONVERSATIONS {
        uuid id PK
        uuid api_key_id FK
        text summary
    }
    RUNS {
        uuid id PK
        uuid conversation_id FK
        text status
        jsonb result
    }
    RUN_EVENTS {
        uuid id PK
        uuid run_id FK
        bigint seq
        text type
    }
    TOOL_CALLS {
        uuid id PK
        uuid run_id FK
        text idempotency_key
        text status
    }
```

`run_events` is the authoritative execution log. Redis is used for fan-out and queue delivery, not as the durable source of truth.

## Request lifecycle

```mermaid
sequenceDiagram
    participant App as Calling application
    participant API as FastAPI
    participant DB as PostgreSQL
    participant Queue as Redis and ARQ
    participant Worker as Agent worker
    participant LLM as LLM provider
    participant Reviewer as Human reviewer

    App->>API: Create conversation
    API->>DB: Store tenant-scoped conversation
    App->>API: Submit run
    API->>DB: Store queued run and event
    API->>Queue: Enqueue execute job
    Queue->>Worker: Deliver run
    Worker->>DB: Lock run and transition to running
    Worker->>LLM: Build context and request completion
    LLM-->>Worker: Text, tool call, or validation retry
    Worker->>DB: Persist response and tool events

    alt Read tool
        Worker->>Worker: Validate and execute tool
        Worker->>DB: Persist result
        Worker->>LLM: Continue agent loop
    else Write tool
        Worker->>DB: Create approval and wait for approval
        DB-->>App: Durable approval-required event
        Reviewer->>API: Approve or reject
        API->>DB: Record decision
        API->>Queue: Resume run
        Queue->>Worker: Continue or cancel
    end

    Worker->>DB: Store final answer or failure
    App->>API: Replay events or follow SSE
```

Run states:

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> running
    running --> succeeded
    running --> failed
    running --> cancelled
    running --> waiting_approval
    waiting_approval --> queued: approved
    waiting_approval --> cancelled: cancel or reject
    waiting_approval --> failed: approval expired
    succeeded --> [*]
    failed --> [*]
    cancelled --> [*]
```

## Quick start

### Docker Compose

Prerequisites:

- Docker Engine with Compose v2
- No local Python installation is required

```powershell
Copy-Item .env.example .env
docker compose up --build -d
docker compose ps
```

Wait until the migrations complete and the API becomes healthy:

```powershell
docker compose ps
```

Create an API key:

```powershell
docker compose exec api python -m app.cli create-api-key --name demo
```

The key is displayed once. Store it in a secret manager or environment variable, never in source control.

Run the packaged demonstration:

```powershell
$env:DEMO_API_KEY="your-development-key" # pragma: allowlist secret
python -m app.demo --api-key "$env:DEMO_API_KEY"
```

Or use the helper target:

```powershell
make demo
```

Useful endpoints:

- Interactive API: http://localhost:8000/docs
- Readiness: http://localhost:8000/health/ready
- Metrics: http://localhost:8000/metrics

Stop the stack:

```powershell
docker compose down
```

Add `-v` only when local database and volume data should also be removed.

### Local development

Prerequisites:

- Python 3.12
- [uv](https://docs.astral.sh/uv/)
- PostgreSQL 16
- Redis 7

```powershell
uv sync
Copy-Item .env.example .env
```

Set infrastructure variables in `.env`, then start migrations:

```powershell
uv run alembic upgrade head
uv run python -m app.cli create-api-key --name local-dev
```

Start the API and worker in separate terminals:

```powershell
uv run uvicorn app.main:app --reload
```

```powershell
uv run arq app.workers.arq_worker.WorkerSettings
```

Use the fake provider and local script for deterministic offline development:

```text
LLM_PROVIDER=fake
FAKE_LLM_SCRIPT=demo/fake_llm_script.json
```

## Integrating with another application

This repository is an HTTP service. Keep agent credentials on the server; do not expose API keys to browsers or mobile binaries.

### Create a conversation and run

```bash
curl -X POST "$AGENT_URL/v1/conversations" \
  -H "Authorization: Bearer $AGENT_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"title":"Customer support"}'
```

Submit a task with an idempotency key:

```bash
curl -X POST "$AGENT_URL/v1/conversations/$CONVERSATION_ID/runs" \
  -H "Authorization: Bearer $AGENT_API_KEY" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: $UNIQUE_REQUEST_ID" \
  -d '{"input":"Summarize recent customer activity","max_steps":10}'
```

The response is immediate:

```json
{
  "run_id": "00000000-0000-0000-0000-000000000000",
  "status": "queued"
}
```

An idempotency key should be derived from your application request. Reusing the same key and body returns the original run.

### Python integration example

```python
import httpx


async def submit_agent_task(
    base_url: str,
    api_key: str,
    conversation_id: str,
    request_id: str,
    task: str,
) -> str:
    async with httpx.AsyncClient(
        base_url=base_url,
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=30,
    ) as client:
        response = await client.post(
            f"/v1/conversations/{conversation_id}/runs",
            json={"input": task, "max_steps": 10},
            headers={"Idempotency-Key": request_id},
        )
        response.raise_for_status()
        return response.json()["run_id"]
```

### Poll or stream progress

Poll the run:

```bash
curl "$AGENT_URL/v1/runs/$RUN_ID" \
  -H "Authorization: Bearer $AGENT_API_KEY"
```

Or stream durable events:

```bash
curl -N "$AGENT_URL/v1/runs/$RUN_ID/stream" \
  -H "Authorization: Bearer $AGENT_API_KEY" \
  -H "Accept: text/event-stream"
```

SSE frames include a durable sequence in `id:`. Reconnect with `Last-Event-ID` to replay from the last consumed event. The stream closes on `run.succeeded`, `run.failed`, or `run.cancelled`.

### Approval workflow

When the run requests a write, it enters `waiting_approval`.

1. Your application discovers pending approvals through `GET /v1/approvals`.
2. A reviewer inspects the approval and requested tool arguments.
3. Your application forwards an approval or rejection:

```bash
curl -X POST "$AGENT_URL/v1/approvals/$APPROVAL_ID/decision" \
  -H "Authorization: Bearer $AGENT_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"decision":"approved","reason":"Reviewed and authorized"}'
```

Approved runs resume from the pending tool call. Rejected runs report a tool failure back to the model. Approval expiry is handled automatically.

### Integration patterns

| Application | Recommended pattern |
| --- | --- |
| Web application | Server-side proxy submits runs and forwards approved SSE events |
| Worker system | Create runs asynchronously and consume terminal events |
| Support workflow | Route pending approvals to a human reviewer interface |
| Enterprise backend | Deploy behind an API gateway with secret and identity management |
| Batch analytics | Submit bounded jobs and poll or replay their final events |

The complete endpoint contract is in [docs/API.md](docs/API.md).

## Configuration

Configuration is environment-driven through Pydantic settings. Required infrastructure variables include:

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | Application PostgreSQL connection |
| `SAMPLE_DATABASE_URL` | Read-only analytics PostgreSQL connection |
| `REDIS_URL` | Queue, pub/sub, and rate-limit connection |
| `INTERNAL_SERVICE_TOKEN` | Shared secret for the internal demonstration service |

Important operational variables:

| Variable | Default | Purpose |
| --- | --- | --- |
| `LLM_PROVIDER` | `fake` | `fake`, `anthropic`, or `openai` |
| `LLM_MODEL` | `fake-model` | Provider model name |
| `MAX_INPUT_CHARS` | `8000` | Maximum submitted task size |
| `RATE_LIMIT_PER_MINUTE` | `60` | Per-key request limit |
| `MAX_STEPS_HARD_CAP` | `25` | Maximum agent steps |
| `TOKEN_BUDGET_DEFAULT` | `50000` | Default token budget |
| `RUN_WALL_CLOCK_TIMEOUT_S` | `300` | Cooperative run deadline |
| `TOOL_TIMEOUT_S` | `15` | Per-tool timeout |
| `APPROVAL_TTL_HOURS` | `24` | Approval lifetime |
| `OTEL_EXPORTER` | `console` | `console`, `otlp`, or `none` |
| `METRICS_ENABLED` | `true` | Enables `/metrics` |

Real provider credentials are required only when a provider is selected. Never commit `.env`, private keys, provider credentials, or generated API keys.

See [.env.example](.env.example) for the development template and [CONTEXT.md](CONTEXT.md) for startup constraints.

## Project structure

```text
app/
├── main.py                 Application factory and startup lifecycle
├── cli.py                  API-key administration
├── api/routes/             HTTP endpoints
├── core/                   Configuration, auth, logging, metrics, tracing
├── db/                     SQLAlchemy models and session management
├── repositories/           SQL-only tenant-scoped persistence
├── services/               Business workflows and streaming
├── agent/
│   ├── loop.py             Resumable agent loop
│   ├── context.py          Context assembly and summaries
│   ├── llm/                Provider adapters and retry behavior
│   ├── tools/              SQL, URL, search, and approval-gated tools
│   └── guardrails/         Input, output, SQL, URL, and injection controls
└── workers/                ARQ worker and approval expiry cron
alembic/                    Database migrations
docs/                       Architecture, API, security, and decision records
skills/                     Repository-specific coding and review skills
tests/
├── unit/                   Fast policy and component tests
├── integration/            PostgreSQL/Redis/API/loop tests
├── security/               Hostile and benign prompt corpus
└── e2e/                    End-to-end and opt-in live-provider tests
```

Repository conventions:

- routers translate HTTP and validate requests;
- services implement workflows;
- repositories own SQL and tenant scoping;
- durable state changes append a run event in the same transaction;
- provider and tool implementations remain outside HTTP route code.

## Development

Common commands:

```powershell
make install
make format
make lint
make typecheck
make test
make test-cov
make check
make pre-commit
```

On Windows, run the underlying commands directly if `make` is unavailable:

```powershell
uv run ruff check .
uv run ruff format --check .
uv run mypy --strict app
uv run pytest -m "not live"
uv run pre-commit run --all-files
```

Before implementing a behavioral change:

1. Read [CONTEXT.md](CONTEXT.md).
2. Read [docs/DECISIONS.md](docs/DECISIONS.md).
3. Preserve the durable-event, idempotency, approval, tenant, and SSE invariants.
4. Add model, repository, service, route, event, test, and documentation changes as needed.

## Testing and quality

The test suite uses PostgreSQL and Redis integration fixtures.

```powershell
uv run pytest -q
```

Test groups:

- `tests/unit` for state, guardrails, providers, metrics, pagination, and redaction;
- `tests/integration` for API, agent loop, tools, approvals, cancellation, and SSE;
- `tests/security` for hostile prompt and tool-output payloads;
- `tests/e2e` for the HTTP demo and opt-in live-provider smoke tests.

Live provider tests require explicit credentials and are skipped by default.

CI pipeline:

```mermaid
flowchart LR
    Push[Push or pull request] --> Lint[Ruff lint and format]
    Lint --> Types[Strict mypy]
    Types --> Test[pytest with PostgreSQL and Redis]
    Test --> Coverage[Coverage threshold]
    Coverage --> Hooks[pre-commit and secret checks]
    Hooks --> Build[Docker image build]
```

Quality gates:

- Ruff lint and formatting
- Strict mypy for `app`
- pytest
- 80% minimum coverage
- pre-commit hooks
- secret and private-key checks
- Docker image build

## Deployment

Recommended minimum deployment topology:

- a load balancer or API gateway in front of stateless API replicas;
- one or more ARQ worker replicas;
- a managed PostgreSQL service;
- a managed Redis service;
- migrations run once by a dedicated deployment job;
- secrets supplied through the platform secret manager;
- approval and operator access restricted to authorized roles.

Deployment flow:

```mermaid
flowchart LR
    Artifact[Build container image] --> Registry[Container registry]
    Registry --> Migration[Run Alembic migration job]
    Migration --> API[Deploy API replicas]
    Migration --> Worker[Deploy worker replicas]
    API --> Ready[Readiness and health checks]
    Worker --> Ready
    Ready --> Traffic[Route application traffic]
```

Run migrations before starting new API or worker code. API startup does not mutate the database schema.

For production, add:

- TLS termination at the gateway;
- database and Redis access restrictions;
- egress controls for URL-fetch tools;
- centralized log and trace retention;
- alerting on queue lag, run failures, approval expiry, and dependency health;
- backups and restore drills for PostgreSQL;
- a body-size limit at the edge proxy.

## Observability

### Structured logs

JSON logs include request and run context when available. API keys, credentials, private-key blocks, and configured secrets are redacted.

### Traces

The trace hierarchy is:

```text
agent.run
├── agent.llm
└── agent.tool
```

Providers, tools, and executions may include durations, usage, cost, status, and bounded allowlisted labels.

### Metrics

The service exports:

- run counts and duration;
- LLM requests, token usage, and estimated cost;
- tool calls and duration;
- approval decisions;
- guardrail triggers;
- active SSE connections.

Label values are normalized against allowlists to prevent unbounded metric cardinality.

## Security

The detailed threat model is in [docs/SECURITY.md](docs/SECURITY.md).

Important controls:

- API keys are random values stored only as SHA-256 hashes;
- resource lookup returns 404 for another tenant;
- Redis rate limits run per API key and fail open on Redis errors;
- SQL tools accept one read-only statement and execute under a read-only database role;
- URL tools block private, link-local, multicast, reserved, and metadata destinations;
- tool output is escaped and wrapped as untrusted model context;
- write tools require an approval decision immediately before execution;
- structured logs and configured extra secrets pass through redaction.

Report suspected vulnerabilities privately to the repository owner. Do not publish secrets or sensitive reproduction data in issues or pull requests.

## Known limitations

- The ticketing service is an in-memory demonstration and is not a durable ticket system.
- Prompt-injection detection is heuristic; approval and least-privilege controls are the hard boundaries.
- URL fetching has a DNS-rebinding race between validation and connection.
- Every active API key has the available route permissions within its tenant; there is no separate per-endpoint RBAC layer.
- Request limits are enforced per field; production gateways should also enforce a total body-size limit.
- The service has no license file. Do not distribute or reuse it without confirming the owner's licensing terms.

## Documentation

| Document | Audience |
| --- | --- |
| [CONTEXT.md](CONTEXT.md) | AI assistants and maintainers needing repository-wide orientation |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Engineers implementing or operating the system |
| [docs/API.md](docs/API.md) | Application developers integrating through HTTP |
| [docs/SECURITY.md](docs/SECURITY.md) | Security reviewers and operators |
| [docs/DECISIONS.md](docs/DECISIONS.md) | Contributors changing deliberate design decisions |
| [docs/PLAN.md](docs/PLAN.md) | Original implementation plan |
| [docs/PROMPTING.md](docs/PROMPTING.md) | Prompt and structured-output conventions |
