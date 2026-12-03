---
name: Prompt Engineering
description: "Write or review prompts in Karpathy-style context engineering with XML-tagged sections, mainly for structured output."
---

# Prompt engineering (Karpathy-style, XML-tagged)

Use when writing or reviewing a prompt, especially one that must generate structured output.
The full rationale and sources are in `docs/PROMPTING.md`.

## Principles

1. **Context engineering, not prompt golf.** Fill the window with exactly the information
   the next step needs. Too little makes the model guess; too much irrelevant text raises
   cost and lowers quality.
2. **Be specific and show examples.** Demonstrate the exact output you want.
3. **Help the model succeed.** Give a role, ask it to work step by step and verify. Modern
   reasoning models do this internally, so ask for the *result*, not a visible monologue.
4. **Paste the full context.** Full error, full file, full background. Do not trim what the
   model needs and hope it infers the rest.
5. **Invite questions** when the task is underspecified.
6. **Use tools for exact work.** Let the model route and explain; let code compute.
7. **Do not persuade.** Emotional appeals and "this is important" do not add capability.
   Specify the pattern and the task.
8. **Iterate in small steps.** One change at a time, then evaluate.
9. **Choose the format deliberately** — JSON, table, diagram or HTML — instead of defaulting
   to prose.
10. **Structure the context with tags.**

## Tagged template

```text
<role>
You are <specific expert>. You optimise for <goal>.
</role>

<task>
<one concrete sentence: what to produce, for whom>
</task>

<context>
<facts, inputs, constraints, links; paste full text, do not summarise away detail the task needs>
</context>

<constraints>
- <hard rule>
- <hard rule>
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
Before answering, check <criteria>. If required information is missing, ask for it.
</verification>
```

## Structured-output rules

- State the schema and include one valid example.
- Forbid markdown fences and extra prose when the consumer parses the result.
- Validate the result, then retry with the concrete validation error. This repo already does
  this via `validation_retry_message` in `app/agent/prompts.py`.
- Keep temperature low and cap output tokens.
- Never give conflicting instructions or several competing roles.

## When tags help

Use tags when the prompt has several sections, when pasted user text could be mistaken for
instructions, or when you want to tune one part independently. Five to eight tags is plenty;
do not nest dozens.

## Review checklist

- [ ] One concrete ask.
- [ ] All needed context present and untrimmed.
- [ ] At least one output example.
- [ ] Explicit output schema or format.
- [ ] Verification or retry instruction.
- [ ] No magic phrases, emotional appeals or contradictory rules.
