# Prompting and context engineering

This project runs an LLM agent, so its own prompt design matters — and contributors also
prompt coding assistants. This document records the prompting approach the repository
follows, based on Andrej Karpathy's public guidance, with an explicit XML-tag structure for
generating outputs.

It is a working guide, not a claim that there is one canonical "Karpathy method". Where a
point comes from a talk summary rather than a direct Karpathy statement, that is noted.

## 1. Context engineering, not prompt golf

Karpathy's June 2025 framing:

> "Context engineering is the delicate art and science of filling the context window with
> just the right information for the next step." — @karpathy

His argument: people hear "prompt engineering" and think of a short task description. In a
real LLM application the hard part is assembling the whole context — task, examples,
retrieved data, tools, state and history — and compacting it into a limited window. Too
little or the wrong form and the model lacks what it needs; too much or irrelevant and cost
rises while quality falls.

Practical consequence: **spend effort on what goes into the window, not on magic phrasing.**
This repository applies the same idea to its agent: `app/agent/context.py` assembles the
window, replays durable events, wraps untrusted tool output and summarises long
conversations rather than dumping everything in.

## 2. The principles

| # | Principle | What it means in practice |
| --- | --- | --- |
| 1 | Put the right information in the window | Include the task, definitions, constraints, data and history the step needs — nothing more. |
| 2 | Be specific and give examples | Show the exact output format and style. The model pattern-matches the region of its training data your examples resemble. |
| 3 | Help the model succeed | Give it a role, ask it to work through the problem and verify the result. Chain-of-thought prompting is the classic example. |
| 4 | Paste full context | Full error message, full file, full background. Do not trim to "save tokens" and make the model guess. |
| 5 | Let it ask | "Ask me questions if you need more information" turns a guessing game into a short clarification loop. |
| 6 | Use tools | Let the model decide and explain; let deterministic code compute, query and fetch. |
| 7 | Do not persuade | Emotional appeals and "this is very important" do not add capability. Define the pattern and the task. |
| 8 | Work in small steps | One change at a time; evaluate, then continue. Avoid "do everything in one prompt". |
| 9 | Choose the format | JSON for machines, tables for comparisons, diagrams or HTML for structure. Do not default to prose. |
| 10 | Structure the context | Delimit sections so the model can tell instructions, data and examples apart. |

### On chain-of-thought

Karpathy's Stanford lecture cites the well-known result that adding "let's think step by
step" moved accuracy on a reasoning benchmark from roughly 17% to about 79%, and a fuller
"let's work this out step by step to be sure we have the right answer" reached about 82%
(as summarised from that lecture). The lesson is not the exact phrase; it is that asking for
deliberation helps models that do not deliberate by default.

For current reasoning models, do **not** force a visible chain-of-thought into the output.
Ask for the answer plus a short justification, or let the model reason internally. Forcing a
monologue wastes tokens and can degrade the result.

### On examples

Karpathy describes the model as a "shape shifter" / statistical imitator of its training
data: a prompt pulls it toward a region of that distribution. Three to five strong examples
of the desired output move it further than adjectives like "professional" or "high quality".

Keep examples:

- few (3–5; more dilutes and costs tokens);
- consistent in format with the required output;
- free of secrets or real customer data;
- free of instructions that conflict with the task.

## 3. The `<>` structure

Karpathy's core point is to **structure the context**. XML-like tags are the concrete,
portable way to do it (and the approach Anthropic documents for Claude). Tags:

- separate instructions from data from examples;
- survive pasted text that itself contains prose or markdown headings;
- let you tune one section without rewriting the prompt;
- give the model an unambiguous place to start and stop.

Use a small, stable vocabulary:

| Tag | Contents |
| --- | --- |
| `<role>` | Who the model is and what it optimises for |
| `<task>` | The one concrete ask |
| `<context>` | Facts, inputs, links, prior state |
| `<constraints>` | Hard rules and limits |
| `<examples>` | Few-shot input/output pairs |
| `<output_format>` | Exact schema or shape, with one valid example |
| `<verification>` | Self-check and clarification instruction |

Rules of thumb:

- Five to eight sections is plenty. Do not nest tags deeply.
- Put untrusted text inside its own tag (this repo uses
  `<tool_output untrusted="true">`).
- Keep tag names stable across a project so prompts are comparable.
- Tags are not a security boundary: escaping and approvals are.

## 4. Canonical template

```text
<role>
You are a <specific expert>. You optimise for <goal>.
</role>

<task>
<one concrete sentence: what to produce, for whom, and why>
</task>

<context>
<the facts, inputs, constraints and links the task needs. Paste full text where detail matters.>
</context>

<constraints>
- <hard rule>
- <hard rule>
- Do not invent facts that are not in <context>.
</constraints>

<examples>
<example>
<input>...</input>
<output>...</output>
</example>
</examples>

<output_format>
<exact schema or shape, plus one valid example>
No prose outside the structured output.
</output_format>

<verification>
Before answering, check that <criteria>. If required information is missing, ask for it.
</verification>
```

### Filled example: structured output

```text
<role>
You are a support-triage assistant. You optimise for accurate, actionable summaries.
</role>

<task>
Summarise the customer message below and classify its urgency.
</task>

<context>
<message>
I was charged twice for order 8812 and nobody has replied for three days.
</message>
</context>

<constraints>
- Use only the message.
- Urgency must be one of: low, medium, high.
</constraints>

<output_format>
{"summary": "<one sentence>", "urgency": "low" | "medium" | "high"}
No markdown, no extra keys.
</output_format>

<verification>
Check that the JSON parses and urgency is one of the three allowed values.
</verification>
```

## 5. Prompting for structured output

For a machine consumer:

1. Name the exact schema, including allowed values and required keys.
2. Show one valid example.
3. Forbid markdown fences and prose around the payload.
4. Validate the result; on failure, retry with the concrete error, not a generic "try again".
5. Keep the temperature low and cap output tokens.
6. Keep the contract in one place so the validator and the prompt cannot drift.

This repository already follows the pattern:

- `SYSTEM_PROMPT` in `app/agent/prompts.py` defines the role, the untrusted-data rule and the
  final-answer shape.
- `FINAL_ANSWER_INSTRUCTION` restates the contract at the end.
- `validation_retry_message` feeds the exact validation error back on a bad answer.

## 6. Anti-patterns

- **Magic phrases.** No incantation replaces missing context.
- **Trimming needed context.** If the model needs the file, paste the file.
- **Role stacking.** "You are a world-class expert genius" adds nothing; be specific.
- **Vague quality words.** Replace "be professional" with an example.
- **Everything in one prompt.** Split into steps you can evaluate.
- **Conflicting instructions.** "Be concise" plus "explain every detail" yields neither.
- **Emotional pressure.** Importance does not change the weights.
- **Unvalidated output.** Parse and validate; do not trust the shape.
- **Too many examples.** Diminishing returns and higher cost.
- **Tag soup.** Do not wrap every sentence in a new element.

## 7. Checklist before sending

- [ ] Is this the smallest context that makes the task solvable?
- [ ] Is there exactly one concrete ask?
- [ ] Does it include the full error/file/background where relevant?
- [ ] Is there at least one example of the desired output?
- [ ] Is the output format explicit, with allowed values?
- [ ] Is there a verification or clarification instruction?
- [ ] Are instructions separated from data (tags or clear delimiters)?
- [ ] Would a validation error be fed back concretely?

## 8. Sources

- Andrej Karpathy, X post on "context engineering", June 2025:
  <https://x.com/karpathy/status/1937902205765607626>
- Karpathy's 2023 "State of GPT" prompting advice, as summarised by Peter Yang:
  <https://x.com/petergyang/status/1665002918075043840>
- Karpathy's Stanford lecture on Software 3.0 and chain-of-thought prompting (as summarised
  in public transcripts; figures above come from that summary).
- Anthropic, "Use XML tags to structure your prompts":
  <https://docs.anthropic.com/en/docs/build-with-claude/prompt-engineering/use-xml-tags>

These are external ideas applied to this repository; the implementation remains the
project's own.
