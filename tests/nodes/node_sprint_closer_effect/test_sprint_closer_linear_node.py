# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every Linear call of the sprint closer is a request to node_linear_ticket_write_effect, sent over the event bus to
the runtime that hosts the node: no GraphQL, no Linear client, no key read and no in-process node in the closer."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket.handlers.ticket.ticket_cli import load_ticket_topics
from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketResult,
)
from omnimarket.models.scm import ModelScmBusReceipt, ModelScmTerminal
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteCompleted,
    ModelTicketWriteFailed,
    ModelTicketWriteRequest,
)
from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer
from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    sprint_closer_sources as sources,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    BusTicketCall,
    LinearTicketNode,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumCloserAction,
    EnumCloserVerdict,
    ModelTicketOutcome,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_bus_call import (
    TicketBusCallError,
)

pytestmark = pytest.mark.unit

CLOSER_ROOT = (
    Path(__file__).parents[3]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_sprint_closer_effect"
)


class RecordingRunner:
    """Stands in for the node: answers each operation the way the write node's result model does."""

    def __init__(self) -> None:
        self.requests: list[dict[str, object]] = []
        self.states: dict[str, str] = {}

    def __call__(self, payload: dict[str, object]) -> dict[str, object]:
        self.requests.append(payload)
        operation = payload["operation"]
        assert isinstance(operation, str)
        op = EnumTicketOperation(operation)
        if op == "list_open":
            return ModelCreateTicketResult(
                status="listed", operation=op, candidate_ids=["OMN-2", "OMN-1"]
            ).model_dump(mode="json")
        ticket = str(payload["ticket_id"])
        if op == "transition":
            self.states[ticket] = str(payload["state"])
        return ModelCreateTicketResult(
            status={
                "read": "read",
                "comment": "commented",
                "transition": "transitioned",
            }[op],
            operation=op,
            ticket_id=ticket,
            title="t",
            assignee="Owner",
            description_body="d" if op == "read" else "",
            comment_id="comment-1" if op == "comment" else "",
            ticket_status=self.states.get(ticket, "In Review")
            if op != "comment"
            else "",
        ).model_dump(mode="json")


def test_activities_call_nodes_every_linear_call_is_a_node_request(
    tmp_path: Path,
) -> None:
    runner = RecordingRunner()
    client = LinearTicketNode(runner, tmp_path)
    assert client.open_issue_ids("proj") == ["OMN-1", "OMN-2"]
    issue = client.read_issue("OMN-7")
    assert (issue.state, issue.assignee, issue.closed) == ("In Review", "Owner", False)
    client.comment("OMN-7", "actor: x\nbody")
    client.set_done("OMN-7")
    assert [r["operation"] for r in runner.requests] == [
        "list_open",
        "read",
        "comment",
        "transition",
        "read",
    ]
    assert runner.requests[4]["ticket_id"] == "OMN-7"
    assert (
        runner.requests[1]["idempotency_key"] != runner.requests[4]["idempotency_key"]
    )
    assert runner.requests[0]["project"] == "proj"
    assert runner.requests[3]["state"] == "Done"
    assert all(str(r["idempotency_key"]) for r in runner.requests)


def test_own_last_comment_is_kept_so_the_fingerprint_rule_can_read_it(
    tmp_path: Path,
) -> None:
    client = LinearTicketNode(RecordingRunner(), tmp_path)
    assert client.read_issue("OMN-7").comment_bodies == ()
    client.comment("OMN-7", "actor: x\nclosed by evidence")
    assert client.read_issue("OMN-7").comment_bodies == (
        "actor: x\nclosed by evidence",
    )
    assert client.read_issue("OMN-8").comment_bodies == ()


class FakeBusCall:
    """The ticket bus call seam: reply to the identity on the received command."""

    def __init__(
        self,
        error: Exception | None = None,
        *,
        state: str = "Done",
        failed: bool = False,
    ) -> None:
        self.error = error
        self.state = state
        self.failed = failed
        self.requests: list[ModelTicketWriteRequest] = []

    def __call__(self, request: ModelTicketWriteRequest) -> ModelScmTerminal:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        topics = load_ticket_topics()
        reply: ModelTicketWriteCompleted | ModelTicketWriteFailed
        if self.failed:
            reply = ModelTicketWriteFailed(
                correlation_id=request.correlation_id,
                operation=request.operation,
                idempotency_key=request.idempotency_key,
                requested_by_lane=request.requested_by_lane,
                requested_by_run=request.requested_by_run,
                reason="guard_refused",
                terminal_failure_cause="guard_refused",
                finding_codes=["x"],
            )
        else:
            assert request.operation is EnumTicketOperation.READ
            assert request.ticket_id
            reply = ModelTicketWriteCompleted(
                correlation_id=request.correlation_id,
                operation=request.operation,
                idempotency_key=request.idempotency_key,
                requested_by_lane=request.requested_by_lane,
                requested_by_run=request.requested_by_run,
                outcome="completed",
                replayed=False,
                result=ModelCreateTicketResult(
                    operation=request.operation,
                    ticket_id=request.ticket_id,
                    status="read",
                    ticket_status=self.state,
                    description_body="d",
                    team=request.team,
                    ok=True,
                    dry_run=False,
                ),
            )
        return ModelScmTerminal(
            receipt=ModelScmBusReceipt(
                correlation_id=request.correlation_id,
                command_topic=topics.command,
                command_envelope_id=uuid4(),
                terminal_envelope_id=uuid4(),
                terminal_topic=topics.failure
                if self.failed and topics.failure
                else topics.success,
            ),
            failed=self.failed,
            payload=reply.model_dump(mode="json"),
        )


def test_bus_runner_sends_the_request_over_the_bus_and_returns_the_result() -> None:
    fake = FakeBusCall()
    out = BusTicketCall(call=fake)(
        {"operation": "read", "ticket_id": "OMN-7", "idempotency_key": "k"}
    )
    assert out["ticket_status"] == "Done"
    assert out["status"] == "read"
    assert out["ticket_id"] == "OMN-7"
    assert out["description_body"] == "d"
    assert out["ok"] is True
    assert out["dry_run"] is False
    (sent,) = fake.requests
    assert sent.requested_by_lane == "sprint-closer-workflow"
    assert sent.operation.value == "read"
    assert sent.ticket_id == "OMN-7"


def test_a_failed_terminal_raises_with_the_nodes_reason_and_codes() -> None:
    fake = FakeBusCall(failed=True)
    with pytest.raises(RuntimeError, match=r"guard_refused.*\['x'\]"):
        BusTicketCall(call=fake)(
            {
                "operation": "transition",
                "ticket_id": "OMN-7",
                "state": "Done",
                "idempotency_key": "k",
            }
        )


def test_no_terminal_raises_as_an_unknown_outcome_not_a_silent_success() -> None:
    fake = FakeBusCall(TicketBusCallError("read for OMN-7: no answer on lane 'dev'"))
    with pytest.raises(RuntimeError, match="unknown outcome"):
        BusTicketCall(call=fake)(
            {"operation": "read", "ticket_id": "OMN-7", "idempotency_key": "k"}
        )


def test_the_default_call_binds_the_dev_lane_and_the_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    def fake_bus_ticket_call(*, bus_lane: str, timeout_s: float) -> FakeBusCall:
        seen.update(bus_lane=bus_lane, timeout_s=timeout_s)
        return FakeBusCall(state="Todo")

    monkeypatch.setattr(sources, "bus_ticket_call", fake_bus_ticket_call)
    BusTicketCall()({"operation": "read", "ticket_id": "OMN-7", "idempotency_key": "k"})
    assert seen == {"bus_lane": "dev", "timeout_s": 90.0}


def test_the_closer_never_runs_the_ticket_node_in_process() -> None:
    for path in CLOSER_ROOT.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert '"node",' not in text, path
        assert "HandlerLinearTicketWriteEffect" not in text, path


def test_the_closer_carries_no_direct_linear_access() -> None:
    for path in CLOSER_ROOT.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "api.linear.app" not in text, path
        assert "urllib.request" not in text, path
        assert "LINEAR_API_KEY" not in text, path


class FailingFirstTicketSources:
    """The first ticket's close attempt raises (a refused Done write, a failed terminal); the second closes."""

    def list_ticket_ids(self, plan: object) -> list[str]:
        return ["OMN-1", "OMN-2"]

    def run_ticket(self, plan: object, ticket_id: str) -> ModelTicketOutcome:
        if ticket_id == "OMN-1":
            raise TicketBusCallError("done_write_refused: dod_verify not PASS")
        return ModelTicketOutcome(
            ticket_id=ticket_id,
            verdict=EnumCloserVerdict.CLOSE,
            action=EnumCloserAction.SET_DONE,
        )


def test_run_once_exits_nonzero_when_a_ticket_left_open_by_a_failed_close(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        runtime_sprint_closer,
        "live_sources",
        lambda _home: FailingFirstTicketSources(),
    )
    rc = runtime_sprint_closer.main(["run-once", "--omni-home", str(tmp_path)])
    captured = capsys.readouterr()
    assert "OMN-2" in captured.out  # the other ticket still ran
    assert "done_write_refused" in captured.err  # the failure is named
    assert rc != 0, "a run that left a ticket open must not report success"
