# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read one run of the ledger append command into its outcome (OMN-28582).

The status and message are sorted by the exit code and the last printed line. Beside them the outcome carries, unjudged,
what the command itself said: the receipt's status, request ids and message, or the captured output when no single receipt
was printed, and how the command ended.
"""

from __future__ import annotations

import json

from pydantic import ValidationError

from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ModelAppendOutcome,
    ModelAppendRun,
)

_STDERR_TAIL_CHARS = 400


def _captured(stream: str | bytes | None) -> str:
    """One captured stream as text; a command stopped at its time limit hands back bytes, or nothing."""
    if isinstance(stream, bytes):
        return stream.decode("utf-8", errors="replace")
    return stream or ""


def _receipt_facts(run: ModelAppendRun) -> dict[str, str]:
    """What the append command printed, as fields of the outcome; nothing here judges the answer.

    A receipt is one line of stdout that reads as a JSON object with a text status and a message within the
    outcome's limit. Exactly one gives its status, request ids and message as they are spelled. None, or
    more than one, gives the captured output instead.
    """
    found: list[dict[str, str]] = []
    for line in _captured(run.stdout).split("\n"):
        try:
            receipt = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(receipt, dict) or not isinstance(receipt.get("status"), str):
            continue
        facts = {
            name: value
            for name, value in (
                ("receipt_status", receipt["status"]),
                ("receipt_id", receipt.get("request_id")),
                ("reused_request_id", receipt.get("reused_request_id")),
                ("receiver_text", receipt.get("message")),
            )
            if isinstance(value, str)
        }
        try:
            ModelAppendOutcome.model_validate({"status": "error", **facts})
        except ValidationError:
            continue
        found.append(facts)
    if len(found) == 1:
        return found[0]
    return {"captured_text": _captured(run.stdout) + _captured(run.stderr)}


def _refusal_text(stdout: str, stderr: str) -> str:
    """Why the append command refused: the receipt it printed on stdout, else the stderr tail.

    The command prints its refusal as one JSON receipt on stdout and writes only diagnostics
    to stderr, so the reason is the receipt's message and never the stderr tail alone.
    """
    last = stdout.strip().splitlines()[-1:] or [""]
    try:
        receipt = json.loads(last[0])
    except json.JSONDecodeError:
        receipt = None
    if isinstance(receipt, dict) and receipt.get("message"):
        return str(receipt["message"])[:400]
    return stderr[-400:] or "refused-without-reason"


def _exit_error_text(returncode: int, stderr: str) -> str:
    """Why the append command died on an exit nothing else claims: the code, then the stderr tail.

    The scheduled unit logs only this message, so the tail travels with the code: a line such as
    ``append-command-exit-69: bus: the lane declaration ... does not exist`` names its own cause.
    The tail is flattened to one line and bounded, so the message stays far inside the model's
    2000-character limit whatever the command wrote; stderr that says nothing names the code alone.
    """
    tail = stderr.strip()[-_STDERR_TAIL_CHARS:].replace("\n", " | ")
    if not tail:
        return f"append-command-exit-{returncode}"
    return f"append-command-exit-{returncode}: {tail}"


def _sorted_outcome(run: ModelAppendRun) -> ModelAppendOutcome:
    """The status and message of a run, sorted by how it ended, its exit code and its last line."""
    stdout, stderr = _captured(run.stdout), _captured(run.stderr)
    if run.returncode is None:
        return ModelAppendOutcome(
            status="error", message=f"append-command-failed:{run.failure}"
        )
    if run.returncode == 75:
        return ModelAppendOutcome(status="pending", message="no receipt in time")
    if run.returncode == 65:
        return ModelAppendOutcome(
            status="refused", message=_refusal_text(stdout, stderr)
        )
    if run.returncode != 0:
        return ModelAppendOutcome(
            status="error", message=_exit_error_text(run.returncode, stderr)
        )
    last = stdout.strip().splitlines()[-1:] or [""]
    try:
        receipt = json.loads(last[0])
    except json.JSONDecodeError:
        return ModelAppendOutcome(status="error", message="receipt-not-json")
    status = receipt.get("status") if isinstance(receipt, dict) else None
    if status in ("accepted", "duplicate", "already-present"):
        return ModelAppendOutcome(
            status="duplicate" if status != "accepted" else "accepted",
            message=str(receipt.get("message", ""))[:300],
        )
    return ModelAppendOutcome(
        status="pending" if status == "pending" else "error",
        message=f"receipt-status-{status}",
    )


class HandlerAppendOutcome:
    """The one reading of an append command's run."""

    def handle(self, request: ModelAppendRun) -> ModelAppendOutcome:
        return _sorted_outcome(request).model_copy(
            update={"ended": request.ended, **_receipt_facts(request)}
        )
