# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One hourly pass over 2000 NOT RUNNING lines completes under the Temporal server's payload limit.

The 08:00Z pass of 2026-12-23 read its 1954 lines in 27 s and then failed at ``group_by_host``: the grouped result
repeated the step argv for every line and passed the server's 2,097,152 byte payload limit. These tests run the real
batch workflow and the real step handlers over 2000 lines; only the step processes and the child proof are stand-ins,
so every payload the pass hands the server is the size the node makes it. They also hold the pass to the number of child
workflows the contract declares, oldest first.

A pass writes its own row only for a line whose proof failed or was proven (the child writes the row of a proof it ends),
and one summary row carrying the count of every other line, so 2000 lines never write more than the declared start cap
plus one rows. A row for every unstarted line made one pass larger than the ledger reader takes in one window.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
from datetime import UTC, datetime, timedelta

import pytest
from temporalio import activity, workflow
from temporalio.exceptions import ApplicationError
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
#: A line with this next step gets a child proof that fails.
FAILS = "fail this proof"


def _number(index: int) -> int:
    return 10_000 + index


def _workflow_id(index: int) -> str:
    return f"omnimarket#{_number(index)}@{_number(index):040x}"


def _lines(failing: frozenset[int] = frozenset()) -> ModelIntegrationReadingBatch:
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
                step=FAILS
                if index in failing
                else "install the declared unit on the host and read its next tick",
                owner="lane-owner",
                read_at=MERGED,
                origin="test-pass",
            )
            for index in range(LINES)
        ),
    )


class _Resolver:
    def __init__(self, unread: frozenset[int] = frozenset()) -> None:
        self.unread = unread

    def merge_sha(self, repository: str, number: int) -> str:
        return "" if number in self.unread else f"{number:040x}"


@workflow.defn(name=WORKFLOW_NAME)
class _StubProof:
    @workflow.run
    async def run(self, plan_json: str) -> str:
        change = json.loads(plan_json)["change"]
        if change.get("next_step") == FAILS:
            raise ApplicationError("stand-in proof failed", non_retryable=True)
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

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        unread: frozenset[int] = frozenset(),
        failing: frozenset[int] = frozenset(),
        running: frozenset[int] = frozenset(),
    ) -> None:
        self.unread = frozenset(_number(i) for i in unread)
        self.failing = failing
        self.running = frozenset(_workflow_id(i) for i in running)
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
                HandlerProveRunningStarter(_Resolver(self.unread))
                .handle(ModelProveRunningStartRequest(batch=_lines(self.failing)))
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
            workflow_id=workflow_id,
            status="RUNNING" if workflow_id in self.running else "COMPLETED",
        ).model_dump_json()


async def _run_pass(
    env: WorkflowEnvironment,
    monkeypatch: pytest.MonkeyPatch,
    batch_id: str,
    *,
    already_proven: int = 0,
    unread: frozenset[int] = frozenset(),
    failing: frozenset[int] = frozenset(),
    running: frozenset[int] = frozenset(),
) -> tuple[_Steps, ModelProveRunningBatchResult | None]:
    steps = _Steps(monkeypatch, unread=unread, failing=failing, running=running)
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
    cap = runtime.contract_config()["batch"]["max_child_starts"]
    assert result.results_written == cap


async def test_a_pass_starts_no_more_children_than_the_contract_declares(
    env: WorkflowEnvironment, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Oldest first; a change already proven takes no start."""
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
    # Every started proof writes its own row; no line without a start has one.
    assert result.results_written == cap


def _cells(row: str) -> dict[str, str]:
    return dict(cell.split("=", 1) for cell in row.split(" | ") if "=" in cell)


async def test_a_summary_row_counts_every_line_that_has_no_proof_of_its_own(
    env: WorkflowEnvironment, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = runtime.contract_config()["batch"]["max_child_starts"]
    proven = 3
    steps, result = await _run_pass(
        env, monkeypatch, "batch-summary", already_proven=proven
    )
    assert result is not None, f"the pass did not complete; sizes {steps.sizes}"
    # The stand-in children write nothing, so every row here is the batch's own: the summary alone.
    (row,) = steps.rows
    cells = _cells(row)
    assert cells["case"] == "pass-summary"
    assert cells["lines_read"] == str(LINES)
    assert cells["started"] == str(cap)
    assert cells["start_cap"] == str(LINES - cap - proven)
    assert cells["already_ended"] == str(proven)
    assert cells["still_running"] == "0"
    assert cells["unresolved"] == "0"
    assert cells["budget_spent"] == "0"
    assert cells["batch"] == "batch-summary"
    assert "pr" not in cells


async def test_a_summary_row_leaves_a_failed_proof_its_own_row(
    env: WorkflowEnvironment, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failed proofs keep their rows; unread shas and running proofs are only counted; never over cap plus one."""
    cap = runtime.contract_config()["batch"]["max_child_starts"]
    failing = frozenset({5, 6})
    unread = frozenset(range(1500, 1510))
    steps, result = await _run_pass(
        env,
        monkeypatch,
        "batch-mixed",
        already_proven=2,
        running=frozenset({0}),
        unread=unread,
        failing=failing,
    )
    assert result is not None, f"the pass did not complete; sizes {steps.sizes}"
    *failed, summary = steps.rows
    assert sorted(_cells(r)["pr"] for r in failed) == sorted(
        f"omnimarket#{_number(i)}" for i in failing
    )
    assert all(_cells(r)["case"] == "child-failed" for r in failed)
    cells = _cells(summary)
    assert cells["unresolved"] == str(len(unread))
    assert cells["still_running"] == "1"
    assert cells["already_ended"] == "1"
    assert cells["start_cap"] == str(LINES - len(unread) - 2 - cap)
    # The stand-in proofs that succeed write no row here; a real one writes one.
    assert len(steps.rows) + (cap - len(failing)) <= cap + 1
    assert result.results_written == cap
