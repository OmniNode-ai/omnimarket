# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A fake ``onex delegate --json`` run in the shape the real command leaves (OMN-27596).

The real command writes ``<state root>/runs/<run id>/receipt.json`` naming its own run and
correlation ids, and prints one envelope line on stdout. The loop takes the run id from
that envelope and only trusts it when the receipt on disk names the same run.
"""

from __future__ import annotations

import json
import subprocess
import uuid
from pathlib import Path

#: The correlation id every fake run below carries, in the envelope and in its receipt.
CORRELATION = "7c0d5b52-1f3e-4a6b-9a52-0d3c9f1e8a11"


def envelope_line(run_id: str) -> str:
    """The one line ``onex delegate --json`` prints on stdout: the receipt envelope."""
    return json.dumps(
        {
            "skill_name": "node_delegate_skill_orchestrator",
            "node_name": "node_delegate_skill_orchestrator",
            "status": "success",
            "correlation_id": CORRELATION,
            "run_id": run_id,
            "exit_code": 0,
            "duration_ms": 1250,
        }
    )


def _graded_receipt(run_id: str, answer: str) -> dict[str, object]:
    """The identity and graded-answer fields of a recorded receipt, by their names.

    The answer the run's own checks graded sits at
    ``receipt.result.terminal_payload.payload.response``; the loop acts on no other text.
    """
    payload = {
        "correlation_id": CORRELATION,
        "response": answer,
        "status": "completed",
        "quality_gate_passed": True,
        "quality_gates_failed": [],
    }
    return {
        "run_id": run_id,
        "correlation_id": CORRELATION,
        "status": "success",
        "receipt": {
            "run_id": run_id,
            "correlation_id": CORRELATION,
            "exit_code": 0,
            "status": "success",
            "result": {
                "wire_correlation_id": CORRELATION,
                "terminal_payload": {
                    "correlation_id": CORRELATION,
                    "payload": payload,
                },
            },
        },
    }


def _overlay(base: dict[str, object], extra: dict[str, object]) -> dict[str, object]:
    """``base`` with ``extra`` laid over it, object by object."""
    merged = dict(base)
    for key, value in extra.items():
        held = merged.get(key)
        if isinstance(held, dict) and isinstance(value, dict):
            merged[key] = _overlay(held, value)
        else:
            merged[key] = value
    return merged


def write_run(
    state: Path,
    argv: list[str],
    result_text: str,
    receipt: dict[str, object] | None = None,
    *,
    graded_response: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Write one run under ``state`` and return the process the real command would.

    ``result_text`` is the model's answer (``result.txt``), and the receipt holds it as
    the graded response. ``receipt`` lays more fields over the receipt, which always
    names its own run and correlation ids. ``graded_response=False`` leaves the graded
    response out, as no recorded run with an answer does.
    """
    run_id = str(uuid.uuid4())
    run_dir = state / "runs" / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "result.txt").write_text(result_text)
    written = _graded_receipt(run_id, result_text)
    if not graded_response:
        del written["receipt"]
    (run_dir / "receipt.json").write_text(
        json.dumps(_overlay(written, receipt or {}))
    )
    return subprocess.CompletedProcess(argv, 0, envelope_line(run_id), "")
