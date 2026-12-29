# Oris Script (OSL)

Oris Script is the explicit command language for the Oris agent. Write a
program instead of a chat message when you want exact, checkable behaviour:
each tool call is visible, branches are explicit, and mistakes are reported
before anything is queued.

The formal definition (tokens, EBNF grammar, static and dynamic semantics,
limits) lives in the docstring of `backend/app/oscript.py`. This page is the
user guide.

## Example

```
let jobs = list_jobs(limit = 5)

if $jobs.count > 0 and not $jobs.failed {
    run wait_for_job(job_id = $jobs.first_id)
    say "Latest job finished."
} else {
    say "Nothing to wait for."
}
```

## Statements

| Statement | Meaning |
|---|---|
| `let name = tool(args…)` | Run a tool and keep its result as `$name`. |
| `run tool(args…)` | Run a tool and keep only the trace. |
| `say value` | Add a line to the reply. |
| `if cond { … } else { … }` | Branch. `else if` chains are allowed. |
| `stop` | End the program. |

Arguments are `name = value`. Values are strings (`"…"`, with `\n \t \" \\`),
numbers, `true`, `false`, `null`, or `$name.field.field`.

## Conditions

`and`, `or`, `not`, parentheses, and the comparisons `== != < <= > >=`.

* `null`, `false`, `0`, `""`, `[]` and `{}` are false; everything else is true.
* A missing field reads as `null`, so `$job.missing == null` is true.
* `and` and `or` short-circuit.
* Ordering needs two numbers or two strings. Comparing across types is an
  error, not a silent `false`.

## Rules checked before anything runs

1. The syntax is valid. Errors report line and column.
2. Every tool is allowed for the profile in use (`general`, `creator`, `media`).
3. Every `$name` is bound by an earlier `let` in scope. A `let` inside an
   `if` branch stays inside that branch.

## Limits

| Limit | Value |
|---|---|
| Source length | 8,000 characters |
| Statements | 80 |
| Block nesting | 4 |
| Tool calls per run | 20 |

There are no loops or recursion, so every script finishes.

## API

* `POST /api/oris/script/check` with `{"source", "profile"}` — parse and check
  only. Returns `{ok, statements, tools}` or `{ok: false, error: {message, line, col}}`.
* `POST /api/oris/sessions/{id}/script` with `{"source", "profile", "context"}` —
  run in a chat session. Static errors return **422** and write nothing. Runtime
  errors return `{ok: false, stage: "run", …}` and keep the steps that ran.
