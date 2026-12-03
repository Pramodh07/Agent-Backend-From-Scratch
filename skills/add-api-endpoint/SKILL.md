---
name: Add API Endpoint
description: "Add or change HTTP surface with route -> schema -> service -> repository layering, tenant scoping, events and tests."
---

# Add an API endpoint

Keep the layering. Routers translate; services hold rules; repositories hold SQL.

## Checklist

1. **Schema** — `app/schemas/...`: Pydantic v2, bounds, `extra="forbid"` where appropriate.
2. **Repository** — `app/repositories/...`: all SQL lives here; every tenant query joins or
   filters `api_key_id`.
3. **Service** — `app/services/...`: business rules, transactions, events; raise typed
   `AppError` subclasses.
4. **Route** — `app/api/routes/...`: authentication and rate-limit dependencies; no business
   logic; translate service results to schemas.
5. **Register** — include the router in `app/main.py`.

## Contract rules

- Errors use the envelope from `app/core/errors.py`. Never hand-build it in a route.
- Another tenant's id returns **404** (`NotFound`), never 403.
- List endpoints use opaque keyset cursors from `app/core/pagination.py`.
- Any client-visible state change appends a `run_events` row **in the same transaction**.
- Idempotent POSTs hash the key and canonical body: same body returns the original resource;
  a different body returns `409 idempotency_conflict`.
- Long work is enqueued, not awaited in the request.

## Tests and docs

- Integration test in `tests/integration/` against real PostgreSQL/Redis: auth required,
  tenant isolation, validation errors, happy path.
- Update `docs/API.md` and the endpoint table in `README.md`.
- Record a new behaviour decision in `docs/DECISIONS.md`.
- Run the quality gates.
