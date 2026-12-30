# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Temporal fill of the lane queue takes no line while the cluster job that fills the queue exists."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_step_admission import (
    HandlerQueueStepAdmission,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_step_admission import (
    ModelQueueStepAdmission,
    ModelQueueStepAdmissionRequest,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    load_queue_config,
    run_verb,
)

pytestmark = pytest.mark.unit

STEP = {"ONEX_RUN_STEP_KEY": "wf-1/plan", "ONEX_RUN_STEP_ATTEMPT": "1"}
SCRIPTS = ["echo cronjob.batch/fill-tick", "exit 1", None]
IDS = ["exists", "unreadable", "no-reader"]


def _env(tmp_path: Path, script: str | None) -> dict[str, str]:
    """The step's environment, with ``script`` standing for the job reader; None leaves no reader on the path."""
    if script is not None:
        reader = tmp_path / "kubectl"
        reader.write_text(f"#!/bin/sh\n{script}\n")
        reader.chmod(0o755)
    return {**STEP, "PATH": str(tmp_path)}


def _admit(tmp_path: Path, verb: str, env: dict[str, str]) -> ModelQueueStepAdmission:
    return HandlerQueueStepAdmission().handle(
        ModelQueueStepAdmissionRequest(
            verb=verb,
            env=env,
            config=load_queue_config(str(tmp_path)),
            store=InMemoryFloorStateStore(),
        )
    )


@pytest.mark.parametrize("script", SCRIPTS, ids=IDS)
@pytest.mark.parametrize("verb", ["queue-plan", "queue-place"])
def test_second_filler_refuses(tmp_path: Path, script: str | None, verb: str) -> None:
    refused = _admit(tmp_path, verb, _env(tmp_path, script)).refused

    assert refused.startswith("second-filler-refused: ")
    assert "fill-tick" in refused


@pytest.mark.parametrize("script", SCRIPTS, ids=IDS)
def test_second_filler_refuses_the_plan_verb_before_it_takes_a_line(
    tmp_path: Path, script: str | None, capsys: pytest.CaptureFixture[str]
) -> None:
    store = InMemoryFloorStateStore()
    queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: pytest.fail("no clock"), lease_ttl_seconds=600
    )
    queue.enqueue(["a"])

    code = run_verb(
        argparse.Namespace(verb="queue-plan", registry_root=str(tmp_path)),
        store=store,
        environ=_env(tmp_path, script),
    )

    assert code != 0
    assert "second-filler-refused" in capsys.readouterr().err
    assert queue.row("a") is None


def test_second_filler_refuses_only_while_the_job_exists(tmp_path: Path) -> None:
    assert _admit(tmp_path, "queue-plan", _env(tmp_path, "exit 0")).refused == ""


def test_second_filler_refuses_nothing_outside_a_temporal_step(tmp_path: Path) -> None:
    env = {"ONEX_RUN_STEP_KEY": "wf-1/plan", "PATH": str(tmp_path)}

    assert _admit(tmp_path, "queue-plan", env).refused == ""
