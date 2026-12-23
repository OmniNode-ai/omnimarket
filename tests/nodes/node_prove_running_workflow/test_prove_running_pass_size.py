# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One hourly pass over 2000 NOT RUNNING lines completes under the Temporal server's payload limit.

The 08:00Z pass of 2026-12-23 read its 1954 lines in 27 s and then failed at ``group_by_host``: the grouped result
repeated the step argv for every line and passed the server's 2,097,152 byte payload limit. These tests run the real
batch workflow and the real step handlers over 2000 lines; only the step processes and the child proof are stand-ins,
so every payload the pass hands the server is the size the node makes it. They also hold the pass to the number of child
workflows the contract declares, oldest first, with one row for every line.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
from datetime import UTC, datetime, timedelta

import pytest
from temporalio import activity, workflow
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

from omnimarket.models.integration_reading import (
    EnumIntegrationGapClass,
    EnumIntegrationState,
    ModelIntegrationReading,
    ModelIntegrationReadingBatch,
)
from omnimarket.nodes.node_prove_running_workflow import (
    runtime_prove_running as runtime,
)
from omnimarket.nodes.node_prove_running_workflow.handlers import (
    HandlerProveRunningStarter,
)
from omnimarket.nodes.node_prove_running_workflow.handlers.handler_prove_running_line_rows import (
    write_line_rows,
)
from omnimarket.nodes.node_prove_running_workflow.handlers.temporal_prove_running import (
    WORKFLOW_NAME,
)
from omnimarket.nodes.node_prove_running_workflow.handlers.temporal_prove_running_batch import (
    BATCH_ACTIVITY_NAME,
    EARLIER_ACTIVITY_NAME,
    ProveRunningBatchWorkflow,
)
from omnimarket.nodes.node_prove_running_workflow.models import (
    ModelProveRunningBatchResult,
    ModelProveRunningBatchStepInput,
    ModelProveRunningEarlier,
    ModelProveRunningStartRequest,
)
from tests.nodes.node_prove_running_workflow.test_prove_running_workflow import (
    env as env,
)

pytestmark = pytest.mark.unit

QUEUE = "prove-running-pass-size"
LINES = 2000
#: The server refuses one payload over this (TMPRL1103).
PAYLOAD_LIMIT_BYTES = 2_097_152
MERGED = datetime(2026, 11, 16, 9, tzinfo=UTC)


def _number(index: int) -> int:
    return 10_000 + index


def _workflow_id(index: int) -> str:
    return f"omnimarket#{_number(index)}@{_number(index):040x}"


def _lines() -> ModelIntegrationReadingBatch:
    return ModelIntegrationReadingBatch(
        as_of=datetime.now(UTC),
        origin="test-pass",
        readings=tuple(
            ModelIntegrationReading(
                repository="omnimarket",
                number=_number(index),
                title=f"Change {index}",
                merged_at=MERGED + timedelta(minutes=index),
                target="a unit the node installs on the dev runtime",
                state=EnumIntegrationState.NOT_RUNNING,
                gap_class=EnumIntegrationGapClass.NEEDS_UNIT,
                gap="unit missing",
                step="install the declared unit on the host and read its next tick",
                owner="lane-owner",
                read_at=MERGED,
                origin="test-pass",
            )
            for index in range(LINES)
        ),
    )


class _Resolver:
    def merge_sha(self, repository: str, number: int) -> str:
        return f"{number:040x}"


@workflow.defn(name=WORKFLOW_NAME)
class _StubProof:
    @workflow.run
    async def run(self, plan_json: str) -> str:
        change = json.loads(plan_json)["change"]
        return json.dumps(
            {
                "workflow_id": workflow.info().workflow_id,
                "outcome": "proved",
                "readings": 1,
                "installed_by_workflow": False,
                "last_reading": {
                    "installed": True,
                    "running": True,
                    "host": change["target"],
                    "revision": change["merge_sha"][:12],
                    "read_at": "2026-12-23T08:00:00Z",
                },
            }
        )


class _Steps:
    """The batch steps in this process, keeping the size of every payload that crosses the server."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.sizes: dict[str, int] = {}
        self.rows: list[str] = []
        self.plans: list[str] = []
        monkeypatch.setattr(runtime, "batch_hosts", lambda *_args: ("host-a", "host-b"))
        self.monkeypatch = monkeypatch

    def _keep(self, step: str, text: str) -> None:
        # The converter sends the string as one JSON value.
        size = len(json.dumps(text).encode())
        self.sizes[step] = max(size, self.sizes.get(step, 0))

    @activity.defn(name=BATCH_ACTIVITY_NAME)
    async def batch_step(self, argv: list[str], step_input_json: str) -> str:
        step = ModelProveRunningBatchStepInput.model_validate_json(step_input_json)
        self._keep(f"{step.step} input", step_input_json)
        if step.step == "read_not_running":
            out = (
                HandlerProveRunningStarter(_Resolver())
                .handle(ModelProveRunningStartRequest(batch=_lines()))
                .model_dump_json()
            )
        elif step.step == "group_by_host":
            printed = io.StringIO()
            self.monkeypatch.setattr(sys, "stdin", io.StringIO(step_input_json))
            with contextlib.redirect_stdout(printed):
                assert runtime.main(["group-by-host"]) == 0
            out = printed.getvalue().strip()
        else:
            code, out = write_line_rows(
                step_input_json,
                lane="prove-running",
                ticket="OMN-24901",
                written_at="2026-12-23T08:00:00Z",
                append=lambda rows, _key, _lane: (
                    self.rows.extend(rows.split("\n")) or (0, "")
                ),
                max_chars=runtime.contract_config()["batch"]["append_max_chars"],
            )
            assert code == 0, out
        self._keep(f"{step.step} result", out)
        return out

    @activity.defn(name=EARLIER_ACTIVITY_NAME)
    async def earlier(self, workflow_id: str) -> str:
        return ModelProveRunningEarlier(
            workflow_id=workflow_id, status="COMPLETED"
        ).model_dump_json()


async def _run_pass(
    env: WorkflowEnvironment,
    monkeypatch: pytest.MonkeyPatch,
    batch_id: str,
    *,
    already_proven: int = 0,
) -> tuple[_Steps, ModelProveRunningBatchResult | None]:
    steps = _Steps(monkeypatch)
    cfg = runtime.contract_config()
    async with Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[ProveRunningBatchWorkflow, _StubProof],
        activities=[steps.batch_step, steps.earlier],
        workflow_runner=UnsandboxedWorkflowRunner(),
    ):
        for index in range(already_proven):
            await env.client.execute_workflow(
                WORKFLOW_NAME,
                json.dumps({"change": {"target": "host-a", "merge_sha": "a" * 40}}),
                id=_workflow_id(index),
                task_queue=QUEUE,
            )
        handle = await env.client.start_workflow(
            ProveRunningBatchWorkflow.run,
            runtime.build_batch_plan(cfg).model_dump_json(),
            id=batch_id,
            task_queue=QUEUE,
            execution_timeout=timedelta(seconds=3240),
        )
        try:
            result = ModelProveRunningBatchResult.model_validate_json(
                await handle.result()
            )
        except Exception:  # the sizes say why
            result = None
    return steps, result


async def test_a_pass_of_2000_lines_stays_under_the_payload_limit(
    env: WorkflowEnvironment, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps, result = await _run_pass(env, monkeypatch, "batch-2000")
    over = {k: v for k, v in steps.sizes.items() if v >= PAYLOAD_LIMIT_BYTES}
    assert not over, f"payloads over the server limit: {over}"
    assert result is not None, "the pass did not complete"
    assert result.lines_read == LINES
    assert result.results_written == LINES


async def test_a_pass_starts_no_more_children_than_the_contract_declares(
    env: WorkflowEnvironment, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Oldest first; a change already proven takes no start; every other line ends in its row without one."""
    cap = runtime.contract_config()["batch"].get("max_child_starts")
    assert isinstance(cap, int), "the contract declares no max_child_starts"
    assert 0 < cap < LINES
    proven = 3
    steps, result = await _run_pass(
        env, monkeypatch, "batch-capped", already_proven=proven
    )
    assert result is not None, f"the pass did not complete; sizes {steps.sizes}"
    assert list(result.started) == [
        _workflow_id(i) for i in range(proven, proven + cap)
    ]
    assert list(result.already_proven_or_running) == [
        _workflow_id(i) for i in range(proven)
    ]
    assert result.results_written == LINES
    # The children write their own rows; the batch writes one for every other line.
    assert len(steps.rows) == LINES - cap
    not_started = [r for r in steps.rows if "case=start-cap" in r]
    assert len(not_started) == LINES - cap - proven
    keys = {r.split(" | pr=")[1].split(" | ")[0] for r in steps.rows}
    assert keys == {
        f"omnimarket#{_number(i)}"
        for i in range(LINES)
        if not proven <= i < proven + cap
    }
