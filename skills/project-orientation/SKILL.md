---
name: Project Orientation
description: "Orient in this repo without scanning it: read CONTEXT.md, then confirm invariants before editing."
---

# Project orientation

Use this when starting work in this repository, after a context reset, or whenever you are
unsure where something lives.

## Do this first

1. Read `CONTEXT.md` at the repo root. It is the single-file handoff: architecture, the 15
   invariants, runbook, test environment, quirks and current state.
2. Read `docs/DECISIONS.md` (D1–D24). Behaviour recorded there is deliberate. Changing it
   requires a new decision entry, not a silent edit.
3. Only then open the specific files the task needs. Do not scan the whole tree.

## Mental model (the short version)

- `run_events` is the durable source of truth; Redis is best-effort fan-out only.
- One executor per run, enforced by a PostgreSQL advisory lock.
- Tool calls are idempotent by
  `sha256(run_id|step_index|tool|canonical_json(args))`; a `succeeded` call is reused.
- Write-risk tools pause the run in `waiting_approval`; the approval row is checked
  immediately before execution.
- Tenant scoping lives in repositories; another tenant's resource is a **404**, not 403.
- The agent loop, providers and tool calling are hand-written. No LangChain or similar.

## Where to look

| Need | Path |
| --- | --- |
| HTTP routes | `app/api/routes/` |
| Request/response schemas | `app/schemas/` |
| Business logic | `app/services/` |
| Agent loop / context / state | `app/agent/loop.py`, `context.py`, `state.py` |
| Guardrails | `app/agent/guardrails/` |
| Providers | `app/agent/llm/` |
| Tools | `app/agent/tools/` |
| Models / migrations | `app/db/models/`, `alembic/versions/` |
| Repositories (all SQL) | `app/repositories/` |
| Worker / cron | `app/workers/` |
| Ops | `docker-compose.yml`, `Dockerfile`, `Makefile`, `.github/workflows/ci.yml` |
| Tests | `tests/unit`, `tests/integration`, `tests/security`, `tests/e2e` |

## Before editing

- Confirm which invariant the change touches (see `CONTEXT.md` section 4).
- Check `docs/API.md` for the public contract and `docs/SECURITY.md` for trust boundaries.
- If you add a dependency, pin it exactly in `pyproject.toml` and refresh `uv.lock`.
