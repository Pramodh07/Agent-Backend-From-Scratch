---
name: Security Review
description: "Review a change against this project's threat model: tenant isolation, approvals, SQL/SSRF, injection, secrets."
---

# Security review

Use before merging anything that touches input, tools, auth, SQL, URLs, prompts, logs or
containers. The full model is in `docs/SECURITY.md`.

## Checklist

- **Auth** — every new `/v1` route depends on the API-key dependency; rate limiting runs
  after auth; SSE query-param auth stays opt-in.
- **Tenant isolation** — repository queries filter `api_key_id`; cross-tenant returns 404.
- **Input** — `sanitize_text`/`sanitize_input` enforce limits and strip control characters;
  no unbounded request field.
- **Prompt injection** — tool output is escaped and wrapped **once** at context assembly;
  detection emits `guardrail.triggered` but does not rewrite evidence.
- **Approvals** — write tools require an `approved` row checked immediately before
  execution; no alternate execution path.
- **SQL** — `validate_sql` parses; one read-only statement; `LIMIT` capped; read-only
  transaction and statement timeout; SELECT-only database role.
- **SSRF** — `url_policy` validates every DNS answer and every redirect hop; scheme, port,
  content-type and byte caps.
- **Secrets** — no new defaults in `Settings`; redaction covers new shapes; no secrets in
  logs, traces or event payloads.
- **Output** — byte caps; final answers validated before persistence.
- **Container** — non-root, no privileged mode, no host network, no Docker socket.

## Run

```powershell
.venv\Scripts\python -m pytest tests/security -q
.venv\Scripts\python -m pytest -m "not live" -q
.venv\Scripts\python -m mypy --strict app
```

## Hard rule

Approvals and least privilege are the real controls; heuristic injection detection is audit
evidence, not a guarantee. Never weaken a control to make a test pass.
