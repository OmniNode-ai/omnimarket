# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Start the join driver and read back what one tick printed or sent (OMN-28247)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from uuid import uuid4

from omnimarket.nodes.node_capture_silence_watch_effect.models import (
    ModelCaptureWatchEvaluation,
)

REPO = Path(__file__).resolve().parents[3]


def drive(
    tmp_path: Path,
    mode: str,
    dsn: str,
    listed: list[dict[str, Any]] | None,
    *,
    store_mode: str = "doc",
) -> dict[str, Any]:
    folder = tmp_path / uuid4().hex
    folder.mkdir()
    request, result = folder / "request.json", folder / "result.json"
    request.write_text(
        json.dumps(
            {"mode": mode, "dsn": dsn, "listed": listed, "store_mode": store_mode}
        )
    )
    module = "tests.nodes.node_capture_silence_watch_effect.join_driver"
    done = subprocess.run(
        [sys.executable, "-m", module, str(request), str(result)],
        cwd=REPO,
        # the child imports the tree under test, whatever the environment has installed
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join((str(REPO / "src"), str(REPO))),
        },
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    run: dict[str, Any] = json.loads(result.read_text(encoding="utf-8"))
    assert Path(run["source"]).is_relative_to(REPO / "src"), "another tree was run"
    return run


def evaluation_of(run: dict[str, Any]) -> ModelCaptureWatchEvaluation:
    return ModelCaptureWatchEvaluation.model_validate_json(
        run["stdout"].strip().splitlines()[-1]
    )


def intents_of(run: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """The dry run's printed topic and payload lines; its log lines are not intents."""
    lines = [line for line in run["stderr"].splitlines() if line.startswith('{"topic"')]
    return [(row["topic"], row["payload"]) for row in map(json.loads, lines)]
