# HTTP API

Base URL: `http://localhost:8000`. Interactive OpenAPI docs: `/docs`.

## Authentication

Send `Authorization: Bearer <api-key>` on every `/v1` endpoint. Create a key with:

```bash
python -m app.cli create-api-key --name local-dev
# or, inside compose:
docker compose exec api python -m app.cli create-api-key --name local-dev
```

The key is printed once. Only its SHA-256 hash is stored.

SSE also accepts `?api_key=` **only** when `SSE_ALLOW_QUERY_AUTH=true` (for browser
`EventSource`, which cannot set headers). Leave it off for server-to-server use.

## Error envelope

Every handled error has the same shape:

```json
{
  "error": {
    "code": "input_too_large",
    "message": "input exceeds the 8000 character limit",
    "request_id": "c1f0…"
  }
}
```

Validation errors add `details.errors` with location/message/type. Common codes:

| HTTP | Code | Meaning |
| --- | --- | --- |
| 400 | `bad_request`, `input_empty`, `invalid_cursor` | malformed request |
| 401 | `unauthorized` | missing or invalid key |
| 404 | `not_found` | unknown or other tenant's resource |
| 409 | `conflict`, `idempotency_conflict`, `invalid_state_transition`, `approval_already_decided`, `run_not_waiting_approval` | conflicting state |
| 410 | `approval_expired` | approval can no longer be decided |
| 413 | `payload_too_large`, `input_too_large` | field limit exceeded |
| 429 | `rate_limited` | per-key limit; see `Retry-After` |
| 502 | `upstream_error` | provider/tool upstream failure |
| 503 | `service_unavailable` | dependency unavailable |

Run failures are reported in `run.error` and the `run.failed` event, not as HTTP errors:
`llm_error`, `token_budget_exceeded`, `max_steps_exceeded`, `wall_clock_timeout`,
`final_answer_invalid`, `unknown_tool_limit`, `approval_expired`, `internal_error`.

## Health and identity

| Method | Path | Auth | Description |
| --- | --- | --- | --- |
| GET | `/health/live` | no | process liveness |
| GET | `/health/ready` | no | PostgreSQL + Redis readiness; 503 when unhealthy |
| GET | `/metrics` | no | Prometheus exposition (404 when disabled) |
| GET | `/v1/whoami` | yes | id, name, prefix and creation time of the key |
| GET | `/v1/tools` | yes | static tool catalogue with risk and JSON schema |

## Conversations

### Create

```bash
curl -sS http://localhost:8000/v1/conversations \
  -H "Authorization: Bearer $DEMO_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"title": "Support triage"}'
```

```json
{"id":"…","title":"Support triage","summary":null,"created_at":"…","updated_at":"…"}
```

### List

`GET /v1/conversations?cursor=<opaque>&limit=20` returns
`{"items": [...], "next_cursor": "…"}`. Cursors are opaque; pass `next_cursor` back as
`cursor` until it is `null`.

### Detail

`GET /v1/conversations/{id}?cursor=<opaque>&limit=50` returns the conversation plus a
cursor-paginated `messages` array.

## Runs

### Submit

```bash
curl -sS http://localhost:8000/v1/conversations/$CONVERSATION_ID/runs \
  -H "Authorization: Bearer $DEMO_API_KEY" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: 8f4c…" \
  -d '{"input":"Find password-reset guidance and create a ticket","max_steps":10}'
```

```json
{"run_id":"…","status":"queued"}
```

Body fields:

| Field | Type | Notes |
| --- | --- | --- |
| `input` | string | required; sanitised and limited by `MAX_INPUT_CHARS` |
| `max_steps` | int ≥ 1, optional | capped by `MAX_STEPS_HARD_CAP` |
| `token_budget` | int ≥ 1, optional | defaults to `TOKEN_BUDGET_DEFAULT` |
| `model` | string, optional | defaults to `LLM_MODEL` |

`Idempotency-Key` is optional but recommended. Repeating the same key and equivalent body
returns the original run; a different body returns `409 idempotency_conflict`.

### Get

`GET /v1/runs/{run_id}` returns status, usage, cost, result/error and timestamps.

### Events

`GET /v1/runs/{run_id}/events?after_seq=0&limit=100` returns
`{"items": [{"id","seq","type","payload","created_at"}], "next_after_seq": 42}`.
`next_after_seq` is `null` when there are no more rows. Events are ordered by the durable
per-run `seq`.

Event types:

`run.queued`, `run.started`, `run.resumed`, `run.waiting_approval`,
`run.cancel_requested`, `run.succeeded`, `run.failed`, `run.cancelled`,
`llm.request`, `llm.response`, `tool.requested`, `tool.started`, `tool.succeeded`,
`tool.failed`, `approval.required`, `approval.decided`, `guardrail.triggered`,
`conversation.summarized`.

### Stream (SSE)

```bash
curl -N http://localhost:8000/v1/runs/$RUN_ID/stream \
  -H "Authorization: Bearer $DEMO_API_KEY" \
  -H "Accept: text/event-stream"
```

```
id: 1
event: run.queued
data: {"id":"…","run_id":"…","seq":1,"type":"run.queued","payload":{"status":"queued"},"created_at":"…"}

id: 7
event: approval.required
data: {"…":"…"}
```

`id` is the durable `seq`. Resume after a disconnect with `Last-Event-ID: <last-seq>`.
Comment frames (`: keepalive`) are sent while idle. The server closes after a terminal event
(`run.succeeded`, `run.failed`, `run.cancelled`). Redis is not authoritative: if it is down,
the stream continues by polling PostgreSQL at the keepalive interval.

### Cancel

`POST /v1/runs/{run_id}/cancel` returns
`{"run_id":"…","status":"running","cancel_requested":true}`. Cancellation is cooperative for
`queued`/`running` runs and immediate for `waiting_approval` runs. Repeating cancel is safe.

## Approvals

### List

`GET /v1/approvals?status=pending&limit=50` returns
`{"items":[{"id","run_id","tool_call_id","status","reason","requested_at","decided_at","expires_at"}]}`.
`status` is `pending` (default), `approved`, `rejected` or `expired`.

### Get

`GET /v1/approvals/{approval_id}` returns one approval owned by the caller.

### Decide

```bash
curl -sS http://localhost:8000/v1/approvals/$APPROVAL_ID/decision \
  -H "Authorization: Bearer $DEMO_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"decision":"approve","reason":"looks safe"}'
```

```json
{
  "approval": {"id":"…","status":"approved","…":"…"},
  "run_status": "queued",
  "enqueued": true
}
```

`decision` is `approve` or `reject`. Repeating the same decision is idempotent (200, no
second event). A different decision returns `409 approval_already_decided`. Deciding an
expired approval returns `410 approval_expired`. A rejection is returned to the model as a
tool failure so it can continue without that action.

## Minimal end-to-end flow

```bash
KEY=$(python -m app.cli create-api-key --name demo | sed -n '2p')
CONV=$(curl -sS http://localhost:8000/v1/conversations \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"title":"demo"}' | python -c 'import json,sys;print(json.load(sys.stdin)["id"])')
RUN=$(curl -sS http://localhost:8000/v1/conversations/$CONV/runs \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"input":"Find guidance and create a ticket"}' \
  | python -c 'import json,sys;print(json.load(sys.stdin)["run_id"])')
curl -N http://localhost:8000/v1/runs/$RUN/stream -H "Authorization: Bearer $KEY"
```

The packaged demo automates the same flow, including the approval step:
`python -m app.demo --api-key "$KEY"`.
