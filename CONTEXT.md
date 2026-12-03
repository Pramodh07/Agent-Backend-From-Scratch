# AI Handoff Context

> **Read this first.** This file exists so a fresh AI coding assistant (or human) can
> continue the project without scanning the whole repository. Last updated **2026-12-03**
> at commit **62d3e62**. If the commit has moved, still read sections 1–8; only section 9
> (current state) may be stale.

## 0. TL;DR

- Production-grade, framework-free async LLM agent backend. All 9 planned phases are done.
- Python 3.12 · FastAPI · Pydantic v2 · PostgreSQL 16 · SQLAlchemy 2 async · Redis 7 · ARQ.
- The agent loop, providers and tool calling are implemented directly. **No LangChain /
  LlamaIndex / agent framework.**
- Every state change is a durable `run_events` row. Runs are crash-resumable. Write tools
  require human approval. Events stream over SSE.
- Quality gates currently pass: ruff, format, `mypy --strict`, 417 tests, ~90.8% coverage,
  pre-commit. Docker and real provider calls are unavailable in the original build
  environment (see section 7).
- Read [docs/DECISIONS.md](docs/DECISIONS.md) before changing behavior. It records D1–D23.
- Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/SECURITY.md](docs/SECURITY.md)
  and [docs/API.md](docs/API.md) for the design and public contract.

## 1. What the service does

1. A tenant authenticates with an API key and creates a conversation.
2. It submits a run (`POST /v1/conversations/{id}/runs`) and gets a run id immediately.
3. An ARQ worker executes the loop: assemble context → LLM call → tool calls → repeat, or
   persist the final answer and succeed.
4. Read tools (`sql_query`, `fetch_url`, `web_search`) run immediately. The write tool
   (`create_ticket`) pauses the run in `waiting_approval`.
5. A reviewer approves/rejects through `POST /v1/approvals/{id}/decision`; the executor
   resumes from the pending tool call.
6. Clients replay `GET /v1/runs/{id}/events` or follow `GET /v1/runs/{id}/stream` (SSE).
7. Everything is logged, traced and exported as bounded Prometheus metrics.

Run states:

```
queued ──▶ running ──▶ succeeded | failed | cancelled
  │           └──────▶ waiting_approval ──▶ queued (decision) | cancelled | failed (expiry)
  └──────────▶ running (worker pickup)
```

## 2. Stack and tooling

| Area | Choice |
| --- | --- |
| Runtime | Python 3.12, uv |
| HTTP | FastAPI, Uvicorn, Pydantic v2, pydantic-settings |
| Data | PostgreSQL 16, SQLAlchemy 2 async, asyncpg, Alembic |
| Queue/cache | Redis 7, ARQ |
| LLM | Direct `httpx` clients: Anthropic Messages, OpenAI Chat Completions, deterministic Fake |
| Guardrails | Pydantic validation, `sqlglot` AST policy, SSRF URL policy, redaction |
| Observability | structlog, prometheus-client, OpenTelemetry |
| Tests | pytest, pytest-asyncio, testcontainers, respx |
| Quality | ruff, mypy strict, pre-commit, detect-secrets |
| Delivery | Multi-stage non-root Dockerfile, Docker Compose, GitHub Actions |

Direct dependencies are pinned exactly in `pyproject.toml`; transitive versions are locked in
`uv.lock`. Use `uv sync --frozen`.

## 3. Repository map (where to look)

### Entry points and core

| Path | Purpose |
| --- | --- |
| `app/main.py` | app factory, lifespan, middleware, error handlers, routers |
| `app/cli.py` | `create-api-key` admin command (only place a plaintext key prints) |
| `app/demo.py` | HTTP-only end-to-end demo client (excluded from coverage) |
| `app/core/config.py` | all settings, limits, cross-field validation, price table |
| `app/core/security.py` | API key generate/hash/verify/prefix |
| `app/core/errors.py` | typed `AppError` hierarchy and JSON error envelope |
| `app/core/logging.py` | structlog JSON, contextvars, redaction processor |
| `app/core/redaction.py` | secret/PII patterns used by logs |
| `app/core/metrics.py` | Prometheus collectors, label allowlists |
| `app/core/tracing.py` | OTel provider/exporter setup |
| `app/core/middleware.py` | request id, context bind/clear, access log |
| `app/core/pagination.py` | opaque base64 keyset cursors |

### Data layer

| Path | Purpose |
| --- | --- |
| `app/db/base.py` | declarative base, naming convention, UUID/timestamp mixins |
| `app/db/session.py` | async engine/session factory, `get_session`, `ping_database` |
| `app/db/models/` | `api_key`, `conversation`, `message`, `run`, `run_event`, `tool_call`, `approval` |
| `app/repositories/` | SQL-only data access; tenant scoping lives here |
| `alembic/versions/0001_api_keys.py` | auth table |
| `alembic/versions/0002_domain_tables.py` | all domain tables |

### Services and agent

| Path | Purpose |
| --- | --- |
| `app/services/runs.py` | create/get/list events/cancel, idempotency, input scan |
| `app/services/approvals.py` | list/get/decide/expire, run locking, resume enqueue |
| `app/services/conversations.py` | conversation create/list/detail/messages |
| `app/services/events.py` | append/serialize/publish durable events |
| `app/services/stream.py` | SSE subscribe-then-replay, dedupe, backfill, keepalive |
| `app/services/rate_limit.py` | atomic Redis Lua sliding window; fails open |
| `app/services/queue.py` | `Enqueuer` protocol + ARQ implementation |
| `app/services/idempotency.py` | request hashing/equality helpers |
| `app/agent/loop.py` | `AgentExecutor`: resume, provider calls, tools, approvals, terminal states |
| `app/agent/context.py` | context window, replayed tool output wrapping, summary |
| `app/agent/state.py` | `RunStatus` and legal transition graph |
| `app/agent/events.py` | `EventType` and terminal event set |
| `app/agent/limits.py` | advisory lock, budget/timeout/cost helpers |
| `app/agent/prompts.py` | system prompt, final-answer instructions |
| `app/agent/guardrails/input.py` | control chars, empty/length checks |
| `app/agent/guardrails/output.py` | FinalAnswer schema and parse/validation |
| `app/agent/guardrails/tool_output.py` | escape/wrap untrusted tool output + injection scan |
| `app/agent/guardrails/sql_policy.py` | sqlglot read-only policy, LIMIT, denied functions |
| `app/agent/guardrails/url_policy.py` | SSRF/DNS/redirect/content-type policy |
| `app/agent/llm/base.py` | provider protocol, `LLMRequest/Response`, `ToolCall`, `Usage` |
| `app/agent/llm/fake.py` | deterministic fake + JSON script loader |
| `app/agent/llm/anthropic_client.py` | Anthropic Messages client |
| `app/agent/llm/openai_client.py` | OpenAI Chat Completions client |
| `app/agent/llm/retry.py` | timeout + exponential backoff/jitter |
| `app/agent/llm/factory.py` | provider selection from settings |
| `app/agent/tools/base.py` | `ToolResult`, canonical JSON, tool-call key, risk |
| `app/agent/tools/registry.py` | tool registry |
| `app/agent/tools/catalog.py` | static discovery metadata |
| `app/agent/tools/factory.py` | shared HTTP client/engine construction |
| `app/agent/tools/sql_query.py` | guarded analytics SQL tool |
| `app/agent/tools/fetch_url.py` | guarded URL fetch |
| `app/agent/tools/web_search.py` | fake and Tavily providers |
| `app/agent/tools/create_ticket.py` | write-risk ticketing tool (approval-gated) |

### API, workers and side services

| Path | Purpose |
| --- | --- |
| `app/api/deps.py` | auth, DB session, rate limit, pagination deps |
| `app/api/routes/conversations.py` | conversation + run submission endpoints |
| `app/api/routes/runs.py` | get/events/stream/cancel endpoints |
| `app/api/routes/approvals.py` | approval list/get/decision endpoints |
| `app/api/routes/tools.py` | tool discovery |
| `app/api/routes/health.py` | live/ready/metrics/whoami |
| `app/workers/arq_worker.py` | `WorkerSettings`, startup/shutdown, execute/resume jobs |
| `app/workers/cron.py` | approval expiry cron |
| `mock_internal_api/main.py` | in-memory ticketing service (outside `app`) |
| `sample_db/` | analytics DDL, seed, SELECT-only role, init script |
| `demo/fake_llm_script.json` | deterministic demo script |
| `scripts/demo.sh`, `scripts/wait-for.sh` | demo and readiness helpers |

### Tests and docs

| Path | Purpose |
| --- | --- |
| `tests/conftest.py` | DB/Redis/testcontainers fixtures, app/client fixtures, truncation |
| `tests/unit/` | policies, state, guardrails, providers, limits, logging, metrics, demo |
| `tests/integration/` | API, loop, tools, approvals, cancel/resume, idempotency, SSE, rate limit |
| `tests/security/` | 30-payload hostile corpus + benign false-positive guard |
| `tests/e2e/` | full HTTP flow; opt-in `live` provider smoke tests |
| `docs/PLAN.md` | original 9-phase plan |
| `docs/DECISIONS.md` | D1–D23: decisions, alternatives, reasons |
| `docs/ARCHITECTURE.md` | components, lifecycle, durability, scaling |
| `docs/SECURITY.md` | threat model, controls, known limitations |
| `docs/API.md` | endpoint/request/response/error contract |

## 4. Invariants and decisions that must not be broken

1. **Durable event log is the source of truth.** Every state change appends `run_events` in
   the same transaction. Redis is best-effort fan-out only.
2. **Per-run monotonic `seq`.** `RunEventRepository.append` locks the run row before
   `max(seq)+1`. Do not replace with a global sequence or retry-on-conflict.
3. **One executor per run.** A PostgreSQL advisory lock is held for the whole execution. A
   duplicate job must become a no-op or observe the terminal state.
4. **Tool calls are idempotent.** `tool_calls.idempotency_key` is
   `sha256(run_id|step_index|tool_name|canonical_json(args))`. A `succeeded` row is reused,
   never re-executed.
5. **Approvals are checked immediately before a write tool executes.** A decision locks the
   run first, then the approval row (same order as cancellation). Decisions are idempotent;
   expiry is handled by an ARQ cron.
6. **Cancel semantics.** `waiting_approval` → `cancelled` synchronously; queued/running are
   cancelled cooperatively between steps. `queued -> cancelled` is deliberately not a legal
   transition.
7. **SSE subscribes before replay**, dedupes by durable `seq`, backfills gaps from the DB,
   polls the DB on keepalive, and closes on terminal events. A Redis outage degrades to DB
   polling, not a failed stream.
8. **Tenant isolation returns 404**, not 403, for another tenant's resource.
9. **Tool output is raw in the event log and wrapped at context-assembly time** as
   `<tool_output untrusted="true" tool="…" call_id="…">` with `&`, `<`, `>` escaped. Never
   persist the wrapper; never double-wrap.
10. **Rate limiting runs after API-key auth**, keyed per API key, atomic Redis sliding
    window, fails open with a warning on Redis failure.
11. **No framework.** No LangChain/LlamaIndex. The loop, providers and tool calling are
    explicit code.
12. **Migrations are one-shot** (`alembic upgrade head` in the `migrate` Compose service),
    never at API startup.
13. **Direct dependencies are pinned exactly**; `uv.lock` is committed. Do not reintroduce
    version ranges.
14. **Prometheus labels are allowlisted** (`model_label`, `tool_label`); unknown values
    become `other`.
15. **Secrets have no defaults**; missing required settings fail startup. Redaction runs on
    every structured log event.

## 5. Runbook

### Docker (when a Docker daemon is available)

```bash
cp .env.example .env
docker compose up --build -d
docker compose ps
docker compose exec api python -m app.cli create-api-key --name demo
export DEMO_API_KEY=sk_live_...
python -m app.demo --api-key "$DEMO_API_KEY"
# or: make demo
```

Services: `postgres`, `analytics`, `redis`, `mock-api`, `migrate`, `api`, `worker`.
The `migrate` service must complete before `api`/`worker` start.

### Local development

```bash
uv sync
uv run alembic upgrade head
uv run python -m app.cli create-api-key --name local-dev
uv run uvicorn app.main:app --reload
uv run arq app.workers.arq_worker.WorkerSettings
```

Set `DATABASE_URL`, `SAMPLE_DATABASE_URL`, `REDIS_URL` and `INTERNAL_SERVICE_TOKEN`.
`FAKE_LLM_SCRIPT=demo/fake_llm_script.json` keeps runs deterministic/offline. For a real
provider set `LLM_PROVIDER=anthropic|openai` plus the matching key and a model in the price
table.

### Commands

```bash
make install / format / lint / typecheck / test / test-cov / check / pre-commit
make migrate / api-key / up / down / logs / demo / wait
```

On Windows PowerShell, call the underlying `uv run …` commands directly.

### Providers

- `LLM_PROVIDER=fake` (default) with optional `FAKE_LLM_SCRIPT`.
- `LLM_PROVIDER=anthropic` with `ANTHROPIC_API_KEY` and `LLM_MODEL`.
- `LLM_PROVIDER=openai` with `OPENAI_API_KEY` and `LLM_MODEL`.
- Search: `WEB_SEARCH_PROVIDER=fake|tavily` + `TAVILY_API_KEY`.
- The fake provider is deterministic and scripts by `when_tool_results` count, which makes it
  resume-safe.

## 6. Testing notes

### Local test environment used during the build (Windows)

These portable services were on non-default ports:

```powershell
$env:TEST_DATABASE_URL="postgresql+asyncpg://postgres@127.0.0.1:63357/agent_test"
$env:TEST_SAMPLE_DATABASE_URL="postgresql+asyncpg://postgres@127.0.0.1:63357/agent_test_sample"
$env:TEST_REDIS_URL="redis://127.0.0.1:6390/0"
```

If those endpoints do not exist in a fresh environment, the fixtures fall back to
testcontainers, and skip with a clear message if Docker is also unavailable. CI supplies the
same variables via PostgreSQL/Redis service containers.

### Commands and expected state

```powershell
.venv\Scripts\python -m pytest -q
# 417 passed, 2 skipped (live provider tests without LIVE_LLM_API_KEY)

.venv\Scripts\python -m pytest -m "not live" --cov=app --cov-report=term-missing --cov-fail-under=80
# ~90.8% total; gate is 80%

.venv\Scripts\python -m ruff check .
.venv\Scripts\python -m ruff format --check .
.venv\Scripts\python -m mypy --strict app
.venv\Scripts\python -m pre_commit run --all-files
```

### Fixtures and markers

- `asyncio_mode = "auto"`, session-scoped loops, warnings are errors.
- `tests/conftest.py` sets required env defaults **before** importing app modules.
- `@pytest.mark.integration` gets an autouse fixture that truncates app tables and flushes
  Redis before and after each test.
- `test_settings` uses `llm_provider="fake"`, `rate_limit_per_minute=10000`,
  `sse_keepalive_seconds=0.2`, `fake_llm_script=None`.
- `mock_internal_api` is outside `app`, excluded from app coverage/mypy; tests import it
  directly.
- `app/demo.py` is excluded from coverage by `pyproject.toml`.
- `@pytest.mark.live` tests require `LIVE_LLM_API_KEY` and `LIVE_LLM_MODEL`; they skip by
  default and CI deselects them.
- Coverage of `app/services/runs.py` and `app/services/approvals.py` reports low despite
  passing behavior tests — a greenlet/coverage tracing artifact. Total coverage remains ~91%.
  Do not chase those line numbers unless you can reproduce a real gap.

### Secrets and pre-commit

`detect-secrets` may flag example credentials in docs/tests. Add an inline
`# pragma: allowlist secret` on the same line. Do not add real secrets to the baseline.

## 7. Environment quirks and blockers from the original build

- **Docker is not installed on the original machine.** `docker compose up`, image builds and
  testcontainers could not be run locally. Compose was YAML-validated and is built in CI.
  If Docker is available now, run `docker compose --env-file .env.example config --quiet`,
  then `docker compose up --build -d`, then `make wait && make demo`.
- **No live provider keys.** The `live` tests were skipped. If keys are available, run
  `LIVE_LLM_API_KEY=… LIVE_LLM_MODEL=… uv run pytest -m live`.
- **Windows/PowerShell host.** Shell examples in docs are mostly bash; use PowerShell
  equivalents. Paths use backslashes locally; the repo is cross-platform.
- **The ticketing service is in-memory.** `create_ticket` exercises real approval and
  idempotency, but tickets reset with the container.
- **DNS-rebinding window** remains between `fetch_url` validation and connection (documented
  in `docs/SECURITY.md`).
- **No per-endpoint RBAC.** Every active key can use every endpoint within its own tenant.
- **Body size** is enforced per field, not by a global middleware cap; put a body-size limit
  at the edge proxy.

## 8. Coding conventions

- Python 3.12, `from __future__ import annotations`, full type hints, async I/O.
- `mypy --strict app` must pass; tests are checked less strictly.
- Routers validate/translate only. Business logic belongs in services. SQL belongs in
  repositories.
- Raise typed `AppError` subclasses; never hand-build error envelopes in routers.
- Use `structlog` (`get_logger`) with structured fields; do not log secrets.
- All timestamps are timezone-aware UTC.
- New behavior needs: model/migration, repository, service, schema, route, event(s), tests,
  docs and (if it is a real decision) a `docs/DECISIONS.md` entry.
- Run the full gate after every change: ruff, format check, mypy strict, pytest, pre-commit.
- Never weaken or delete a test to make it pass; fix the behavior or the test's incorrect
  assertion (the tool-output wrapper tests were corrected, not loosened).

## 9. Current state

All phases are complete:

| Phase | Commit | Content |
| --- | --- | --- |
| 1 | `ec47341` | scaffold, config, auth, health, tooling, Docker/CI skeleton |
| 2 | `2ea873e` | domain schema, state machine, event log, conversation/run APIs |
| 3 | `77fcfe0` | resumable loop, providers, context, budget/cost, FinalAnswer, worker |
| 4 | `f262aea` | guarded tools, SQL/SSRF/search, mock ticketing, `create_ticket`, discovery |
| 5 | `2f7be26` | approvals, decisions, expiry cron, cancel/resume, concurrency tests |
| 6 | `89debb4` | SSE with subscribe-then-replay, dedupe, backfill, keepalive |
| 7 | `04ef1cd` | rate limiting, untrusted output isolation, injection scan, security corpus |
| 8 | `1a8118a` | run/llm/tool tracing, metrics assertions, structured log tests |
| 9 | `62d3e62` | full Compose, demo, pinned deps, docs, e2e/live tests, CI gates |

`git status` is clean. The working tree includes:

- 417 passing tests, 2 live tests skipped by default.
- ~90.8% total coverage.
- Green ruff, format, mypy strict, pre-commit.
- Valid Compose YAML with 7 services (Docker itself not executed locally).
- Demo script JSON loads and the HTTP demo flow is covered by
  `tests/e2e/test_end_to_end.py`.

## 10. Suggested next steps (only if asked)

There are no known functional gaps. If the goal is to verify the production stack:

1. On a machine with Docker: `cp .env.example .env`, `docker compose up --build -d`,
   `make wait`, `make demo`, then inspect `/docs`, `/health/ready` and `/metrics`.
2. On a machine with provider keys: run the `live` tests and a real provider demo by setting
   `LLM_PROVIDER`/`LLM_MODEL` and the key.
3. Before adding a feature, read `docs/DECISIONS.md` and `docs/API.md`; preserve the
   invariants in section 4 and add tests + docs with the change.
