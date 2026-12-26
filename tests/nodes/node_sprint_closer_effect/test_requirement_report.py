# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The requirement report gives the closer's own reading, and ticket creation only reports it (OMN-28564)."""

from __future__ import annotations

from collections.abc import Callable, Sequence

import pytest

from omnimarket.handlers.handler_lane_intake import ModelLaneIntakePolicy
from omnimarket.models.model_requirement_report import (
    EnumRequirementReportStatus,
    ModelRequirementReport,
    ModelRequirementReportRequest,
)
from omnimarket.nodes.node_create_ticket.handlers.handler_create_ticket import (
    HandlerCreateTicket,
    ModelCreateTicketRequest,
    ModelTicketGuardDecision,
)
from omnimarket.nodes.node_create_ticket.tests.test_draft_create import (
    AssumedLinear,
    _request,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    handler_requirement_report,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_requirement_report import (
    HandlerRequirementReport,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_falsifier import (
    parse_falsifiers,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_requirements import (
    read_requirements,
)

pytestmark = pytest.mark.unit

TEXT = """## Acceptance criteria

- [ ] AC1: the thing is built -- falsifier: `uv run pytest tests/test_a.py -q` fails at the merge base
- [ ] AC2: integrated: seen on a lab host -- falsifier: the reading lacks it
- [ ] AC3: the words are kind -- falsifier: a reader disagrees
- [ ] ac-4: written another way -- falsifier: `uv run pytest tests/test_a.py -q`
"""


def _report(text: str) -> ModelRequirementReport:
    return HandlerRequirementReport().handle(
        ModelRequirementReportRequest(ticket_text=text)
    )


def test_same_answer_as_the_closer() -> None:
    report = _report(TEXT)
    numbers, holds = read_requirements(TEXT)
    typed = {f.label: f for f in parse_falsifiers(TEXT)}

    assert report.status is EnumRequirementReportStatus.REPORTED
    assert report.report_version == "1.0.0"
    assert tuple(r.requirement for r in report.requirements) == numbers
    assert [r.label for r in report.requirements] == ["AC1", "AC2", "AC3", "ac-4"]
    assert [r.falsifier_class for r in report.requirements] == [
        typed["AC1"].kind.value,
        typed["AC2"].kind.value,
        typed["AC3"].kind.value,
        "unread",
    ]
    assert report.closer_holds == holds
    assert [r.readable for r in report.requirements] == [True, True, False, False]
    assert report.requirements[3].holds == ("malformed",)
    assert report.requirements[3].reason == holds[-1]


def test_every_offered_form_passes_the_closer() -> None:
    unreadable = next(r for r in _report(TEXT).requirements if not r.readable)
    assert unreadable.passing_forms
    for form in unreadable.passing_forms:
        filled = (
            form.replace("<test file>", "tests/test_a.py")
            .replace("<name>", "built")
            .replace("<what must be true>", "it holds")
            .replace("<what is read on the lab>", "it is seen")
            .replace("<the reading that shows it false>", "it is not seen")
        )
        filled_report = _report(filled)
        assert [r.readable for r in filled_report.requirements] == [True], filled


def test_empty_doubled_skipped_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    empty = _report("  \n")
    assert empty.status is EnumRequirementReportStatus.EMPTY_TEXT
    assert empty.requirement_count == 0
    assert empty.counts is not None
    assert (empty.counts.unreadable.count, empty.counts.unreadable.of) == (0, 0)

    assert _report("Words only.").status is EnumRequirementReportStatus.NO_REQUIREMENTS

    text = (
        "- [ ] AC1: one -- falsifier: `uv run pytest tests/test_a.py`\n"
        "- [ ] AC1: two -- falsifier: `uv run pytest tests/test_a.py`\n"
        "- [ ] AC4: four -- falsifier: `uv run pytest tests/test_a.py`\n"
    )
    report = _report(text)
    assert report.requirement_count == 2
    assert report.requirements[0].holds == ("doubled",)
    assert report.skipped_labels == ("AC2", "AC3")
    assert report.counts is not None
    counts = report.counts.model_dump()
    assert {name: value["of"] for name, value in counts.items()} == dict.fromkeys(
        counts, 2
    )
    assert counts["doubled"]["count"] == 1
    assert counts["skipped"]["count"] == 2
    assert counts["malformed"]["count"] == 0
    assert counts["unreadable"]["count"] == 1
    assert counts["test_run"]["count"] == 2

    def broken(_: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
        raise ImportError("no reader")

    monkeypatch.setattr(handler_requirement_report, "read_requirements", broken)
    gone = _report(text)
    assert gone.status is EnumRequirementReportStatus.READER_UNAVAILABLE
    assert gone.unavailable_reason == "ImportError"
    assert gone.requirement_count is None
    assert gone.counts is None


class _AdmitGuard:
    def check(self, tool_input: dict[str, object]) -> ModelTicketGuardDecision:
        del tool_input
        return ModelTicketGuardDecision(admitted=True, guard_path="/test/guard.py")


class _Client:
    def __init__(self) -> None:
        self.descriptions: list[str] = []

    def create_ticket(
        self,
        *,
        title: str,
        description: str,
        team: str,
        parent: str | None,
        assignee_id: str | None = None,
        label_names: Sequence[str] = (),
    ) -> tuple[str, str]:
        del title, team, parent, assignee_id, label_names
        self.descriptions.append(description)
        return "OMN-90001", "https://linear.example/OMN-90001"


def _broken_reporter(ticket_text: str) -> ModelRequirementReport:
    raise TimeoutError("reader did not answer")


def _creator(
    client: _Client,
    reporter: Callable[[str], ModelRequirementReport] | None = None,
) -> HandlerCreateTicket:
    return HandlerCreateTicket(
        linear_client=client,
        ticket_guard=_AdmitGuard(),
        lane_intake_policy=ModelLaneIntakePolicy(
            label="lane-created", stamp_prefix="created-by-lane:"
        ),
        lane_id="test-lane",
        requirement_reporter=reporter,
    )


def test_creation_reports_and_never_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ONEX_AUTOMATION_ACTOR_ID", raising=False)
    client = _Client()
    request = ModelCreateTicketRequest(title="A ticket", description=TEXT)

    result = _creator(client).handle(request)

    assert (result.status, result.ticket_id, result.ok) == (
        "created",
        "OMN-90001",
        True,
    )
    assert result.requirement_report == _report(client.descriptions[0])
    assert result.requirement_report is not None
    named = [r for r in result.requirement_report.requirements if not r.readable]
    assert [r.label for r in named] == ["AC3", "ac-4"]
    assert all(r.passing_forms for r in named)

    dry = _creator(client).handle(request.model_copy(update={"dry_run": True}))
    assert dry.requirement_report == result.requirement_report

    failed = _creator(client, _broken_reporter).handle(request)
    assert (failed.status, failed.ticket_id) == ("created", "OMN-90001")
    assert failed.requirement_report is not None
    assert (
        failed.requirement_report.status
        is EnumRequirementReportStatus.READER_UNAVAILABLE
    )
    assert failed.requirement_report.unavailable_reason == "TimeoutError"
    assert len(client.descriptions) == 2


def test_creation_reports_and_never_refuses_on_the_draft_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONEX_AUTOMATION_ACTOR_ID", raising=False)
    linear = AssumedLinear()
    request = ModelCreateTicketRequest.model_validate(_request())

    dry = linear.handler("example-lane").handle(
        request.model_copy(update={"dry_run": True})
    )
    assert linear.writes == []
    created = linear.handler("example-lane").handle(request)

    assert (created.route, created.ok) == ("draft", True)
    filed = _report(linear.writes[-1])
    assert filed.status is EnumRequirementReportStatus.REPORTED
    assert [r.label for r in filed.requirements] == ["AC1"]
    assert created.requirement_report == filed
    assert (dry.route, dry.dry_run) == ("draft", True)
    assert dry.requirement_report == filed
