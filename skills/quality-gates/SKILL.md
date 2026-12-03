---
name: Quality Gates
description: "Run and fix this repo's gates: ruff, format check, mypy strict, pytest and pre-commit, including the Postgres/Redis test environment."
---

# Quality gates

Run these after **every** change and before every commit. All must pass.

## Commands (repo root)

Windows PowerShell:

```powershell
.venv\Scripts\python -m ruff check .
.venv\Scripts\python -m ruff format --check .
.venv\Scripts\python -m mypy --strict app
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m pre_commit run --all-files
```

bash / macOS / Linux:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy --strict app
uv run pytest -q
uv run pre-commit run --all-files
```

## Test environment

Integration tests need PostgreSQL and Redis. Supply endpoints; otherwise the fixtures try
testcontainers and then skip.

```powershell
$env:TEST_DATABASE_URL="postgresql+asyncpg://postgres@127.0.0.1:5432/agent_test"
$env:TEST_SAMPLE_DATABASE_URL="postgresql+asyncpg://postgres@127.0.0.1:5432/agent_test_sample"
$env:TEST_REDIS_URL="redis://127.0.0.1:6379/0"
```

Use the ports your local services actually listen on (the original build used 63357 and
6390).

## Expected result on a clean tree

- `417 passed, 2 skipped` (the skips are the opt-in `live` provider tests). Counts grow as
  tests are added; skips are expected without `LIVE_LLM_API_KEY`.
- Coverage gate is 80%; the project targets 85%+:
  `pytest -m "not live" --cov=app --cov-report=term-missing --cov-fail-under=80`.
- `mypy --strict app` is clean; tests are not strictly typed.
- `pre_commit` runs ruff, format, mypy and `detect-secrets`.

## Rules

- Fix the cause. Never weaken or delete a test to go green.
- Do not skip the gates "until the end"; run them per change.
- `detect-secrets` false positive: append `# pragma: allowlist secret` on that exact line.
- `app/services/runs.py` and `app/services/approvals.py` can report low line coverage
  because of greenlet tracing; only chase it if you can show a real uncovered branch.
- `mock_internal_api/` is outside `app`, so it is excluded from coverage and mypy.
