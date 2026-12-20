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


def write_run(
    state: Path,
    argv: list[str],
    result_text: str,
    receipt: dict[str, object] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Write one run under ``state`` and return the process the real command would.

    ``result_text`` is the model's answer (``result.txt``); ``receipt`` adds fields to the
    receipt, which always names its own run and correlation ids.
    """
    run_id = str(uuid.uuid4())
    run_dir = state / "runs" / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "result.txt").write_text(result_text)
    (run_dir / "receipt.json").write_text(
        json.dumps({"run_id": run_id, "correlation_id": CORRELATION, **(receipt or {})})
    )
    return subprocess.CompletedProcess(argv, 0, envelope_line(run_id), "")
