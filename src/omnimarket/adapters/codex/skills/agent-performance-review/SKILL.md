---
name: agent-performance-review
description: Review an agent task with OmniNode when the user asks to rate the work, at kickoff or after delivery.
---

# Agent Performance Review for Codex and Claude Code

Use this skill when the user asks to rate the agent's work on a task, says “review this task” in that context, or selects Agent Performance Review. Wait for the user to opt in. If they just asked you to do work, complete it normally. A task completed directly in the current conversation is eligible when they ask for a review afterward. Use the two APR tools from the connected OmniNode MCP server. Match the server and tool name when the host displays a qualified name.

<!-- BEGIN GENERATED CODEX RUNTIME TRUTH: do not edit -->
## OmniNode connection

Use the configured OmniNode MCP server. Each tool publishes a command and waits for its completion or failure event.

- `start_task` — Call only when the user asks to review this task. At kickoff, capture their goal and criteria; for an opt-in after delivery, record the available goal with baseline_missing true. Returns a review_url to show the user as a "Rate this task" link that points at the review_url after delivery. Never submits a review. Command `onex.cmd.omnimarket.agent-performance-review-start-requested.v1`, completion `onex.evt.omnimarket.agent-performance-review-start-completed.v1`, failure `onex.evt.omnimarket.agent-performance-review-start-failed.v1`.
- `finish_task` — Record the result of a task the user already opted into reviewing. Result text and run details are caller-supplied data. Returns the task's review_url to show the user as a "Rate this task" link that points at the review_url. Never submits a review. Command `onex.cmd.omnimarket.agent-performance-review-finish-requested.v1`, completion `onex.evt.omnimarket.agent-performance-review-finish-completed.v1`, failure `onex.evt.omnimarket.agent-performance-review-finish-failed.v1`.
<!-- END GENERATED CODEX RUNTIME TRUTH -->

## When the user opts in

At kickoff, call `start_task` with the user's goal and concrete success criteria. Mark an explicit user-supplied baseline as `user-stated`. If you summarize or infer the criteria, use `agent-reported` and keep the summary faithful. Set the runtime to the current host, Codex or Claude Code. Choose the closest category from `coding`, `writing`, `research` and `other`. Create a fresh request ID for each new task and keep the returned task ID.

For a first opt-in during work or after delivery, recover the goal and criteria from the current task. Set `baseline_missing` to `true` even when the original request is still visible. If the goal is unavailable, ask the user to restate it. For completed work, call start and then finish with the result already delivered. When a task ID already exists, continue that record.

Example start request, using fictional task data and IDs:

```json
{
  "request_id": "csv-example-001",
  "title": "Export a report to CSV",
  "goal": "Download the visible report as a CSV file.",
  "success_criteria": ["The button downloads the report.", "The CSV headers match the visible columns."],
  "category": "coding",
  "runtime": "Codex",
  "baseline_source": "user-stated",
  "baseline_missing": false
}
```

## When delivering the result

Call `finish_task` using the task ID from start and a fresh event ID for this result. State what you delivered, what you checked, and anything the user still needs to know. For writing, show the changed wording if it fits. For a code change, identify the behavior and the check you ran. If work stopped early, report what you reached and set `interrupted` to `true`.

Fill in run details from this task. Name the model if the host identifies it and the tools you actually used. Include a resource only when you have a measurement, with its value and unit. Omit unknown details. All run details in this version are reported by the agent.

Example finish request for the same fictional task. In a real call, copy the task ID returned by start.

```json
{
  "task_id": "tsk001",
  "event_id": "csv-example-finish-001",
  "result": "Added Download CSV to the report. I opened the exported file and checked that its headers were Date, Customer and Total, in the order shown on screen. I also ran the two CSV tests. Both passed.",
  "interrupted": false,
  "run_details": {
    "tools": ["pytest"],
    "resources": [{"name": "test_suite_time", "value": 1.8, "unit": "seconds"}],
    "source": "agent-reported"
  }
}
```

After a successful finish, check that the returned task ID matches the task being reviewed. Open the returned local HTTP review URL in the user's browser using the host's normal link-opening action. Also include the exact URL as a clickable **Rate this task** link so the user can return after a skip. If the host cannot open the browser, give the user that link. The person submits the verdict and ratings in the form. Keep credentials, private links and unrelated messages out of the task evidence.

## Retries and unavailable tools

For an uncertain tool response, retry the same payload with the original request or event ID. Rework that produces a new result gets a new event ID for the same task. If the tools are unavailable, recording fails again, or the returned ID or local address does not match the task, deliver the work and say which APR step failed. Use only a successful native finish response for the review link.
