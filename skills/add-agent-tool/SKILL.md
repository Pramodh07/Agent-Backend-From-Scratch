---
name: Add Agent Tool
description: "Add a new LLM-callable tool end-to-end: schema, risk, registry, catalogue, guardrails, approval and tests."
---

# Add an agent tool

Use when the model should be able to call a new capability. Every step is required.

## 1. Implement the tool

Create `app/agent/tools/<name>.py` implementing the protocol in `app/agent/tools/base.py`:

- attributes: `name`, `description`, `input_schema` (JSON schema), `risk` (`read` or `write`)
- `async def run(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult`

Validate arguments with a Pydantic model (`extra="forbid"`, bounds, enums) **before** any I/O.
Return `ToolResult.success(...)` or `ToolResult.failure(...)`; do not raise for expected
failures.

## 2. Decide the risk and policy

- `read`: may run immediately, but still needs a timeout, a size cap and an allowlist.
- `write`: requires human approval. The executor checks the approval row immediately before
  execution; never add a path that bypasses it.
- External calls: short timeout, stable idempotency key, no credentials in arguments or
  output.
- Reuse `app/agent/guardrails/url_policy.py` for URLs and `sql_policy.py` for SQL. Do not
  hand-roll network or SQL checks.

## 3. Register and expose

- Wire it in `app/agent/tools/factory.py` so the API and worker share one registry.
- Add discovery metadata to `app/agent/tools/catalog.py` (name, description, risk, schema).
- Update any test that asserts the tool list.

## 4. Guardrails

- Cap output at `MAX_TOOL_OUTPUT_BYTES` before returning.
- Persist raw output; context assembly wraps it **once** as
  `<tool_output untrusted="true" tool="..." call_id="...">`. Never persist the wrapper.
- If output can contain instructions, rely on the existing injection scan; do not rewrite
  the evidence.

## 5. Tests

- Unit: valid args, rejected args, failure mapping, policy rejections, truncation.
- Integration: happy path; timeout/failure returned to the model; write tool pauses the run
  and resumes after approval.
- Add a security test if the tool introduces a new trust boundary.

## 6. Docs

- `docs/ARCHITECTURE.md` tool list, `docs/API.md` `/v1/tools` if the contract changes.
- `docs/DECISIONS.md` entry if the tool adds a new trust boundary.
- `CONTEXT.md` if an invariant or the tool map changes.
