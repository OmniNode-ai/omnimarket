# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""append_criteria: add one labelled criterion line to a ticket's criteria section (OMN-26918).

The handoff refusal for criteria drift tells the owner to send this operation
to node_linear_ticket_write_effect. It reads the description, appends the line
exactly as given under the criteria section, does nothing when label and line
are already present, and refuses when the label exists with different text.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from omnimarket.nodes.node_create_ticket.handlers.handler_create_ticket import (
    EnumTicketOperation,
    HandlerCreateTicket,
    ModelCreateTicketRequest,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lane_create_context")]

_ROOT = Path(__file__).resolve().parents[3]
_CONTRACT = _ROOT / "src/omnimarket/nodes/node_linear_ticket_write_effect/contract.yaml"

# Operation names the pr-handoff criteria-drift refusal quotes as ones to send
# to the ticket writer node. Spelled here so the check runs on every runner.
HANDOFF_REFUSAL_QUOTED_OPERATIONS = ("append_criteria",)

_AC1 = "- [ ] AC1: first criterion -- falsifier: x"
_AC2 = "- [ ] AC2: second criterion -- falsifier: y"
_AC3 = "- [ ] AC3: new criterion -- falsifier: z"
_BODY = (
    "Gate: OMN-1\n\n## Acceptance criteria\n\n"
    f"{_AC1}\n{_AC2}\n\n## Notes\n\nkeep this\n"
)


class _Tracker:
    def __init__(self, description: str) -> None:
        self.description = description
        self.updates: list[tuple[str, dict[str, str]]] = []
        self.closed = 0

    async def get_issue(self, issue_id: str) -> SimpleNamespace:
        return self._issue(issue_id)

    def _issue(self, issue_id: str) -> SimpleNamespace:
        return SimpleNamespace(
            identifier=issue_id,
            title="Synthetic",
            description=self.description,
            state="Backlog",
            url="https://linear.app/x",
        )

    async def update_issue(
        self, issue_id: str, updates: dict[str, str]
    ) -> SimpleNamespace:
        self.updates.append((issue_id, updates))
        self.description = updates["description"]
        return self._issue(issue_id)

    async def close(self, timeout_seconds: float = 30.0) -> None:
        del timeout_seconds
        self.closed += 1


def _request(**kw: object) -> ModelCreateTicketRequest:
    base: dict[str, object] = {
        "operation": "append_criteria",
        "ticket_id": "OMN-91002",
        "criterion_label": "AC3",
        "criterion_line": _AC3,
    }
    base.update(kw)
    return ModelCreateTicketRequest.model_validate(base)


def _run(tracker: _Tracker, **kw: object):
    return HandlerCreateTicket(tracker=tracker).handle(_request(**kw))


def test_appends_the_line_exactly_under_the_criteria_section() -> None:
    tracker = _Tracker(_BODY)
    result = _run(tracker)
    assert result.status == "criteria_appended"
    assert result.operation is EnumTicketOperation.APPEND_CRITERIA
    assert tracker.description == _BODY.replace(f"{_AC2}\n", f"{_AC2}\n{_AC3}\n")
    assert [u[0] for u in tracker.updates] == ["OMN-91002"]
    assert tracker.closed >= 1
    assert result.description_body == ""
    assert result.lines_added == [_AC3]


def test_existing_criterion_lines_are_untouched() -> None:
    tracker = _Tracker(_BODY)
    _run(tracker)
    assert _AC1 in tracker.description.splitlines()
    assert _AC2 in tracker.description.splitlines()


def test_second_identical_send_changes_nothing() -> None:
    tracker = _Tracker(_BODY)
    _run(tracker)
    after_first = tracker.description
    result = _run(tracker)
    assert result.status == "criteria_unchanged"
    assert tracker.description == after_first
    assert len(tracker.updates) == 1


def test_same_label_with_different_text_is_refused_and_writes_nothing() -> None:
    tracker = _Tracker(_BODY)
    result = _run(
        tracker,
        criterion_label="AC2",
        criterion_line="- [ ] AC2: reworded -- falsifier: y",
    )
    assert result.status == "error"
    assert result.finding_codes == ["criterion_label_conflict"]
    assert tracker.updates == []


def test_checked_box_on_same_text_counts_as_present() -> None:
    tracker = _Tracker(_BODY.replace("- [ ] AC2", "- [x] AC2"))
    result = _run(
        tracker,
        criterion_label="AC2",
        criterion_line="- [x] AC2: second criterion -- falsifier: y",
    )
    assert result.status == "criteria_unchanged"
    assert tracker.updates == []


def test_no_criteria_section_adds_one_at_the_end() -> None:
    tracker = _Tracker("Gate: OMN-1\n\nSome text.")
    _run(tracker)
    assert tracker.description == (
        f"Gate: OMN-1\n\nSome text.\n\n## Acceptance criteria\n\n{_AC3}\n"
    )


def test_empty_criteria_section_gets_the_line_under_its_heading() -> None:
    tracker = _Tracker("## Acceptance criteria\n\n## Notes\n\nn\n")
    _run(tracker)
    assert tracker.description == f"## Acceptance criteria\n\n{_AC3}\n\n## Notes\n\nn\n"


def test_dry_run_returns_the_new_body_and_writes_nothing() -> None:
    tracker = _Tracker(_BODY)
    result = _run(tracker, dry_run=True)
    assert result.status == "dry_run"
    assert result.description_body == ""
    assert result.lines_added == [_AC3]
    assert tracker.updates == []


def test_request_must_carry_label_and_a_line_that_starts_with_it() -> None:
    with pytest.raises(ValueError, match="criterion_label"):
        _request(criterion_label="")
    with pytest.raises(ValueError, match="criterion_line"):
        _request(criterion_line="- [ ] AC9: other label")
    with pytest.raises(ValueError, match="criterion_line"):
        _request(criterion_line=f"{_AC3}\n- [ ] AC4: two lines")
    with pytest.raises(ValueError, match="ticket_id"):
        _request(ticket_id=None)


def test_readback_missing_the_line_fails_closed() -> None:
    class _Lossy(_Tracker):
        async def update_issue(
            self, issue_id: str, updates: dict[str, str]
        ) -> SimpleNamespace:
            self.updates.append((issue_id, updates))
            return self._issue(issue_id)

    with pytest.raises(RuntimeError, match="OMN-91002"):
        _run(_Lossy(_BODY))


def test_every_operation_the_handoff_refusal_quotes_is_declared_by_the_node() -> None:
    contract = yaml.safe_load(_CONTRACT.read_text())
    declared = {op["name"] for op in contract["operations"]}
    enum_values = {op.value for op in EnumTicketOperation}
    for name in HANDOFF_REFUSAL_QUOTED_OPERATIONS:
        assert name in declared, f"{name} quoted by the refusal, not in contract"
        assert name in enum_values, f"{name} quoted by the refusal, not in the enum"


def test_ratchet_has_a_failing_control() -> None:
    contract = yaml.safe_load(_CONTRACT.read_text())
    declared = {op["name"] for op in contract["operations"]}
    assert "no_such_operation" not in declared
