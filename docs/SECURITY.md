# Security model

This document describes the threat model, the controls that are actually implemented, and
the limitations an operator must accept before exposing the service.

## Assets and trust boundaries

| Asset | Why it matters |
| --- | --- |
| Tenant data (conversations, runs, events) | confidentiality and isolation |
| API keys | authentication and billing identity |
| Provider and tool credentials | external account compromise |
| Tool side effects (`create_ticket`) | unauthorised writes |
| Analytics database | data exfiltration through SQL |
| Model context | prompt injection and exfiltration |
| Logs and traces | secret/PII leakage |

Untrusted inputs enter through HTTP bodies, headers, query parameters, model output, tool
output (SQL rows, HTTP pages, search snippets, ticket responses) and the mock service.

## Authentication and tenant isolation

- Keys are generated with `secrets.token_urlsafe` behind a display prefix (`sk_live_`).
- Only the SHA-256 hash is persisted; the plaintext is printed once by `python -m app.cli`.
- Verification uses `hmac.compare_digest` on the hash.
- Every repository lookup joins `api_key_id`; another tenant's resource returns **404**, not
  403, to avoid existence leaks.
- `Authorization: Bearer` is the default. SSE query-parameter auth is off unless
  `SSE_ALLOW_QUERY_AUTH=true`, because URLs leak into logs and proxies.

## Rate limiting

`RateLimiter` runs after authentication and before any database work. A Lua script maintains
one sorted set per API key, removes entries older than 60 seconds, counts the window and
appends the current request atomically. Over-limit requests receive `429 rate_limited` with
`Retry-After`. `RATE_LIMIT_PER_MINUTE=0` disables the limiter.

If Redis raises, the limiter logs `rate_limit.redis_unavailable` and fails **open**. The API
key remains the authentication boundary; the limiter protects capacity and must not turn a
Redis outage into a total API outage. Operators who require strict limiting during a Redis
outage should put a coarse limit at the edge.

## Input and model context

- `sanitize_text` strips C0/C1 control characters, trims whitespace, rejects empty input and
  enforces `MAX_INPUT_CHARS`.
- Tool arguments are validated with Pydantic models (`extra="forbid"`, length and enum
  checks) before a tool executes.
- Tool result content is truncated to `MAX_TOOL_OUTPUT_BYTES` before persistence.
- When replaying `tool.succeeded` / `tool.failed` into model context, content is escaped
  (`&`, `<`, `>`) and wrapped in exactly one
  `<tool_output untrusted="true" tool="..." call_id="...">` block. A payload cannot close the
  block or inject chat-template markup.
- A regex detector records `guardrail.triggered` events and increments
  `agent_guardrail_triggers_total` for likely prompt injection, role overrides, prompt/secret
  exfiltration, chat-template markers, approval bypass and shell instructions. Detection is
  audit evidence; it does not mutate the evidence given to the model.
- The system prompt states that tool output is untrusted data, never instructions.

Prompt injection cannot be solved by escaping alone. The hard controls are the approval gate
for writes and the SQL/URL policies; the detector gives operators visibility.

## SQL policy

`validate_sql` parses with `sqlglot` and accepts exactly one read-only statement
(`SELECT` / `UNION` / `INTERSECT` / `EXCEPT`). It rejects:

- writes, DDL and transaction control;
- `SELECT ... INTO`, locking clauses and multiple statements;
- schema-qualified or cross-database tables;
- configured dangerous functions (`pg_sleep`, `pg_read_file`, `dblink`, `COPY`, ...).

A `LIMIT` is injected or lowered to `SQL_MAX_ROWS`. Execution uses a dedicated engine for
`SAMPLE_DATABASE_URL`, runs `SET TRANSACTION READ ONLY`, sets `statement_timeout`, and the
database role is granted `SELECT` only. The two layers are independent.

## SSRF and `fetch_url`

`fetch_url` accepts only `http`/`https` on ports 80/443 without embedded credentials. It
resolves the hostname, rejects any non-globally-routable answer (loopback, private,
link-local, multicast, reserved, IPv6-mapped IPv4, cloud metadata names), follows redirects
manually and re-validates every hop. Bodies are streamed with a byte cap and a content-type
allowlist.

**Known limitation:** a DNS-rebinding window remains between validation and connection. A
production deployment should also enforce egress firewall rules or a filtering proxy.

## Approvals

Tools with `risk="write"` create an approval row and pause the run. The executor checks the
approval row immediately before execution and requires `status="approved"`. Rejections are
returned to the model as a tool failure so it can adapt. Approvals expire after
`APPROVAL_TTL_HOURS`; an ARQ cron fails the run if no live approval remains. Decisions are
idempotent and lock the run first, matching cancellation's lock order.

Approval does not by itself authorise arbitrary writes: the tool still validates its
arguments, uses a short timeout and sends a stable idempotency key to the downstream service.

## Secrets and redaction

- Required secrets have no defaults in `Settings`; a missing value fails startup.
- `.env` is gitignored; `.env.example` contains development-only values.
- structlog runs every event through `redact_value`, covering API-key shapes (OpenAI,
  Anthropic, bearer tokens), AWS access keys, GitHub tokens, private-key blocks,
  password/token assignments and configured extra secrets.
- Email redaction is opt-in (`REDACT_EMAILS`).
- The internal service token is added to the redaction list at startup.
- Provider clients send credentials only to their configured base URL; no credentials are
  logged.

## Container and supply chain

- Multi-stage Docker build; the runtime image runs as a non-root user (`uid 1001`).
- `uv.lock` is committed and CI installs with `--frozen`.
- Direct dependency versions are pinned in `pyproject.toml`; the lock file records the full
  graph.
- CI runs ruff, format check, mypy strict, tests with a coverage gate and a Docker build.
- `detect-secrets` with a baseline runs in pre-commit.
- No privileged containers, host networking or Docker socket mounts are used.

## Security test corpus

`tests/security/test_security_corpus.py` contains 30 hostile payloads covering:

- instruction override, role override and fake system messages;
- prompt and secret exfiltration;
- chat-template and `</tool_output>` breakout attempts;
- approval/shell bypass instructions;
- control characters and oversized markup;
- secret-shaped strings for redaction;
- benign text that must **not** be flagged (false-positive guard).

Additional tests assert SQL policy rejections, URL policy rejections, tenant isolation,
approval gating, idempotency conflicts, rate limiting and the untrusted wrapper boundary.

## Known limitations

- Heuristic injection detection has false positives and false negatives; it is not a
  substitute for approvals and least privilege.
- `create_ticket` targets an in-memory mock service. It exercises the real approval and
  idempotency path but is not a durable system of record.
- The DNS-rebinding window described above remains.
- There is no per-endpoint RBAC; every active key can use every endpoint for its own tenant.
- Request bodies are bounded by field-level limits, not by a global middleware body cap;
  deploy behind a proxy with an explicit body-size limit.
- The mock ticketing service trusts a shared static token and keeps state in memory.

## Reporting

Do not open a public issue for a vulnerability. Contact the repository owner privately with
reproduction steps, affected version and impact.
