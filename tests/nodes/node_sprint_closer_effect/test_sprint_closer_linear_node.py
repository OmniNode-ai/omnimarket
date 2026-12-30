# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every Linear call of the sprint closer is a request to node_linear_ticket_write_effect, sent over the event bus to
the runtime that hosts the node: no GraphQL, no Linear client, no key read and no in-process node in the closer."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from pydantic import JsonValue

from omnimarket.handlers.ticket.ticket_cli import load_ticket_topics
from omnimarket.models.model_operating_limits import ModelSprintCloserRunLimits
from omnimarket.models.scm import ModelScmBusReceipt, ModelScmTerminal
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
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
    ModelTicketSelection,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_bus_call import (
    TicketBusCallError,
)
from tests.helpers.operating_limits import limits
from tests.nodes.node_sprint_closer_effect.closer_seam import approval_of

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

    def __call__(self, payload: dict[str, object]) -> dict[str, object]:
        self.requests.append(payload)
        op = payload["operation"]
        if op == "read":
            return {
                "ticket_id": payload["ticket_id"],
                "title": "t",
                "description_body": "d",
                "ticket_status": "In Review",
                "assignee": "Owner",
                "judged": {
                    "issue_id": "uuid-7",
                    "state_id": "st-review",
                    "assignee_id": "user-owner",
                    "updated_at": "2026-12-01T00:00:00.000Z",
                },
            }
        return {"status": "ok"}


def test_activities_call_nodes_every_linear_call_is_a_node_request(
    tmp_path: Path,
) -> None:
    runner = RecordingRunner()
    client = LinearTicketNode(runner, tmp_path)
    issue = client.read_issue("OMN-7")
    assert (issue.state, issue.assignee, issue.closed) == ("In Review", "Owner", False)
    client.comment("OMN-7", "actor: x\nbody")
    assert issue.read is not None
    assert issue.read.judged is not None
    client.set_done("OMN-7", issue.read.judged)
    assert [r["operation"] for r in runner.requests] == [
        "read",
        "comment",
        "transition",
    ]
    assert runner.requests[2]["state"] == "Done"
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


def _terminal(*, failed: bool, payload: dict[str, object]) -> ModelScmTerminal:
    topics = load_ticket_topics()
    return ModelScmTerminal(
        receipt=ModelScmBusReceipt(
            correlation_id=uuid4(),
            command_topic=topics.command,
            command_envelope_id=uuid4(),
            terminal_topic=topics.failure if failed else topics.success,
        ),
        failed=failed,
        payload=cast(dict[str, JsonValue], payload),
    )


class FakeBusCall:
    """The ticket bus call seam: records each request and answers with one terminal."""

    def __init__(self, answer: ModelScmTerminal | Exception) -> None:
        self.answer = answer
        self.requests: list[ModelTicketWriteRequest] = []

    def __call__(self, request: ModelTicketWriteRequest) -> ModelScmTerminal:
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_bus_runner_sends_the_request_over_the_bus_and_returns_the_result() -> None:
    fake = FakeBusCall(
        _terminal(
            failed=False,
            payload={"outcome": "completed", "result": {"ticket_status": "Done"}},
        )
    )
    out = BusTicketCall(call=fake)(
        {"operation": "read", "ticket_id": "OMN-7", "idempotency_key": "k"}
    )
    assert out == {"ticket_status": "Done"}
    (sent,) = fake.requests
    assert sent.requested_by_lane == "sprint-closer-workflow"
    assert sent.operation.value == "read"
    assert sent.ticket_id == "OMN-7"


def test_a_failed_terminal_raises_with_the_nodes_reason_and_codes() -> None:
    fake = FakeBusCall(
        _terminal(
            failed=True,
            payload={
                "outcome": "failed",
                "reason": "guard_refused",
                "finding_codes": ["x"],
            },
        )
    )
    with pytest.raises(RuntimeError, match=r"guard_refused.*\['x'\]"):
        BusTicketCall(call=fake, approval=approval_of("OMN-7"))(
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
        return FakeBusCall(
            _terminal(
                failed=False,
                payload={"outcome": "completed", "result": {"ticket_status": "Todo"}},
            )
        )

    monkeypatch.setattr(sources, "bus_ticket_call", fake_bus_ticket_call)
    BusTicketCall(timeout_seconds=90.0)(
        {"operation": "read", "ticket_id": "OMN-7", "idempotency_key": "k"}
    )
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

    def start_run(self, *, own_reader: bool = False) -> ModelSprintCloserRunLimits:
        return limits()

    def list_tickets(self, plan: object) -> ModelTicketSelection:
        return ModelTicketSelection(ticket_ids=("OMN-1", "OMN-2"))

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


NODE = "LinearTicketNode"
BUS_CALL = "BusTicketCall"
# The one function that builds the bus call for the closer (OMN-28562): it takes the lane and the approval reader.
COMPOSITION = "closer_ticket_call"


def _last_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else ""


def _over_the_bus_call(call: ast.Call) -> bool:
    """The first argument is built on the spot by the composition function, with no stand-in passed to it."""
    runner = call.args[0] if call.args else None
    return (
        isinstance(runner, ast.Call)
        and _last_name(runner.func) == COMPOSITION
        and all(isinstance(arg, ast.Name) for arg in runner.args)
        and not runner.keywords
    )


def _is_the_composed_call(call: ast.Call) -> bool:
    """Exactly the lane it was given, the given reader or the strict one, and no write without a claim."""
    given = {k.arg: k.value for k in call.keywords}
    if call.args or set(given) != {"bus_lane", "approval", "claim_required"}:
        return False
    approval, claim = given["approval"], given["claim_required"]
    return (
        ast.unparse(given["bus_lane"]) == "bus_lane"
        and isinstance(approval, ast.BoolOp)
        and isinstance(approval.op, ast.Or)
        and ast.unparse(approval)
        == "approval or StrictApprovalReader(bus_lane=bus_lane)"
        and isinstance(claim, ast.Constant)
        and claim.value is True
    )


def _constructions(source: str) -> list[int]:
    """Lines that build the bus call anywhere but in the composition function, or build it there another way."""
    tree = ast.parse(source)
    allowed = {
        id(call)
        for function in ast.walk(tree)
        if isinstance(function, ast.FunctionDef) and function.name == COMPOSITION
        for statement in function.body
        if isinstance(statement, ast.Return)
        and isinstance(call := statement.value, ast.Call)
        and _is_the_composed_call(call)
    }
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and _last_name(node.func) == BUS_CALL
        and id(node) not in allowed
    ]


def _uses_past_the_bus_call(source: str) -> list[int]:
    """Lines that build the ticket node over anything but the bus call, or hand its class on under another name."""
    tree = ast.parse(source)
    allowed: set[int] = set()
    found: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign | ast.arg) and node.annotation:
            allowed.update(id(part) for part in ast.walk(node.annotation))
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.returns:
            allowed.update(id(part) for part in ast.walk(node.returns))
        elif isinstance(node, ast.Call) and _last_name(node.func) == NODE:
            if _over_the_bus_call(node):
                allowed.add(id(node.func))
        elif isinstance(node, ast.ImportFrom | ast.Import):
            found += [
                node.lineno
                for name in node.names
                if name.name in (NODE, BUS_CALL) and name.asname
            ]
    for node in ast.walk(tree):
        named = _last_name(node) == NODE or (
            isinstance(node, ast.Constant) and node.value == NODE
        )
        if named and id(node) not in allowed:
            found.append(cast("ast.expr", node).lineno)
    return found


@pytest.mark.parametrize(
    "source",
    [
        "LinearTicketNode(runner, d)",
        "LinearTicketNode(run=runner, state_dir=d)",
        "LinearTicketNode(run=BusTicketCall(), state_dir=d)",
        "LinearTicketNode(BusTicketCall(call=fake), d)",
        "LinearTicketNode(BusTicketCall(lane, 1.0, fake), d)",
        "LinearTicketNode(BusTicketCall(**given), d)",
        "LinearTicketNode(lambda p: BusTicketCall()(p), d)",
        "sources.LinearTicketNode(runner, d)",
        "build = LinearTicketNode",
        "class Quiet(LinearTicketNode): pass",
        "from m import LinearTicketNode as Tickets",
        "from m import BusTicketCall as B",
        "getattr(sources, 'LinearTicketNode')(runner, d)",
    ],
)
def test_a_ticket_node_past_the_bus_call_is_found(source: str) -> None:
    assert _uses_past_the_bus_call(source)


def test_production_builds_the_ticket_node_over_the_bus_call_only() -> None:
    """The stored approval of a live Done is asked in BusTicketCall: a node over another runner would write unasked."""
    root = CLOSER_ROOT.parents[1]
    texts = {p: p.read_text(encoding="utf-8") for p in root.rglob("*.py")}
    naming = {p: t for p, t in texts.items() if NODE in t}
    built = [
        call
        for text in naming.values()
        for call in ast.walk(ast.parse(text))
        if isinstance(call, ast.Call) and _last_name(call.func) == NODE
    ]
    assert built, "no production constructor was read, so nothing was judged"
    found = {
        str(p.relative_to(root)): lines
        for p, t in naming.items()
        if (lines := _uses_past_the_bus_call(t))
    }
    assert not found
    composed = {p: t for p, t in texts.items() if f"def {COMPOSITION}" in t}
    assert len(composed) == 1, "one composition function, in one file"
    others = {
        str(p.relative_to(root)): lines
        for p, t in texts.items()
        if BUS_CALL in t and (lines := _constructions(t))
    }
    assert not others


GOOD_COMPOSITION = (
    "def closer_ticket_call(bus_lane, approval=None):\n"
    "    return BusTicketCall(bus_lane=bus_lane, "
    "approval=approval or StrictApprovalReader(bus_lane=bus_lane), claim_required=True)\n"
)


def test_the_composed_bus_call_is_the_one_construction() -> None:
    assert _constructions(GOOD_COMPOSITION) == []


@pytest.mark.parametrize(
    ("written", "planted"),
    [
        ("claim_required=True", "claim_required=False"),
        (", claim_required=True", ""),
        ("approval or StrictApprovalReader(bus_lane=bus_lane)", "always_approved"),
        ("approval or StrictApprovalReader(bus_lane=bus_lane)", "lambda: approve()"),
        ("bus_lane=bus_lane, approval", "bus_lane='dev', approval"),
        ("claim_required=True", "claim_required=True, call=fake"),
        ("def closer_ticket_call", "def another_call"),
    ],
    ids=[
        "claim-off",
        "claim-default",
        "approves-always",
        "approves-by-lambda",
        "lane-default",
        "own-transport",
        "another-function",
    ],
)
def test_a_composition_that_disables_the_rule_is_found(
    written: str, planted: str
) -> None:
    assert written in GOOD_COMPOSITION
    assert _constructions(GOOD_COMPOSITION.replace(written, planted, 1))
