# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Replace or remove one criterion line through the ticket write node (OMN-27663).

A description that carries one label twice must be repairable through the node: the
line is named by its exact current text, the same ownership refusal as other writes
applies, and the result carries hashes and added lines, never the description.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from click.testing import CliRunner
from pydantic import ValidationError

from omnimarket.handlers.ticket import ticket_cli
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteCompleted,
    ModelTicketWriteFailed,
    ModelTicketWriteRequest,
)
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)
from tests.nodes.node_create_ticket.test_compact_result import _handler, _Tracker

pytestmark = pytest.mark.unit

_FIRST = "- [ ] AC1: first criterion -- falsifier: x"
_SECOND = "- [ ] AC1: second criterion -- falsifier: y"
_RENAMED = "- [ ] AC2: second criterion -- falsifier: y"


def _body(*criteria: str) -> str:
    lines = "\n".join(criteria)
    return f"Gate: OMN-1\n\n## Acceptance criteria\n\n{lines}\n\n## Notes\n\nsecret body text\n"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _run(
    tracker: _Tracker, operation: str, line: str, **fields: Any
) -> ModelTicketWriteCompleted | ModelTicketWriteFailed:
    node = HandlerLinearTicketWriteEffect(handler_factory=lambda _: _handler(tracker))
    request = ModelTicketWriteRequest.model_validate(
        {
            "operation": operation,
            "ticket_id": "OMN-91002",
            "criterion_line": line,
            "requesting_principal": "worker",
            "correlation_id": uuid4(),
            "idempotency_key": str(uuid4()),
            "requested_by_lane": "lane-test",
            **fields,
        }
    )
    terminal = asyncio.run(node.handle(request))
    assert isinstance(terminal, ModelTicketWriteCompleted | ModelTicketWriteFailed)
    return terminal


def test_criterion_line_replace_brings_a_two_label_description_to_one_per_line() -> (
    None
):
    before = _body(_FIRST, _SECOND)
    tracker = _Tracker(description=before)
    terminal = _run(tracker, "replace_criterion", _SECOND, replacement_line=_RENAMED)
    assert isinstance(terminal, ModelTicketWriteCompleted)
    assert terminal.result.status == "criterion_replaced"
    assert tracker.description == _body(_FIRST, _RENAMED)
    assert terminal.result.lines_added == [_RENAMED]
    assert terminal.result.description_sha256_before == _sha(before)
    assert terminal.result.description_sha256_after == _sha(tracker.description)
    assert "secret body text" not in terminal.model_dump_json()


def test_criterion_line_replace_remove_drops_only_the_named_line() -> None:
    tracker = _Tracker(description=_body(_FIRST, _SECOND))
    terminal = _run(tracker, "remove_criterion", _SECOND)
    assert isinstance(terminal, ModelTicketWriteCompleted)
    assert terminal.result.status == "criterion_removed"
    assert tracker.description == _body(_FIRST)
    assert terminal.result.lines_added == []
    assert "secret body text" not in terminal.model_dump_json()


def test_criterion_line_replace_remove_of_identical_twins_keeps_one() -> None:
    tracker = _Tracker(description=_body(_FIRST, _FIRST))
    terminal = _run(tracker, "remove_criterion", _FIRST)
    assert isinstance(terminal, ModelTicketWriteCompleted)
    assert tracker.description == _body(_FIRST)


@pytest.mark.parametrize("operation", ["replace_criterion", "remove_criterion"])
def test_criterion_line_replace_refuses_another_principals_ticket(
    operation: str,
) -> None:
    tracker = _Tracker(assignee="someone-else", description=_body(_FIRST, _SECOND))
    extra = {"replacement_line": _RENAMED} if operation == "replace_criterion" else {}
    terminal = _run(tracker, operation, _SECOND, **extra)
    assert isinstance(terminal, ModelTicketWriteFailed)
    assert terminal.reason == "assigned_to_other_principal"
    assert tracker.updates == []


def test_criterion_line_replace_refuses_a_line_that_is_not_the_exact_text() -> None:
    tracker = _Tracker(description=_body(_FIRST, _SECOND))
    terminal = _run(tracker, "remove_criterion", "- [ ] AC1: second criterion")
    assert isinstance(terminal, ModelTicketWriteFailed)
    assert terminal.finding_codes == ["criterion_line_not_found"]
    assert tracker.updates == []


def test_criterion_line_replace_refuses_a_replacement_that_repeats_a_label() -> None:
    other = "- [ ] AC2: third criterion -- falsifier: z"
    tracker = _Tracker(description=_body(_FIRST, _SECOND, other))
    terminal = _run(tracker, "replace_criterion", _SECOND, replacement_line=_RENAMED)
    assert isinstance(terminal, ModelTicketWriteFailed)
    assert terminal.finding_codes == ["criterion_label_conflict"]
    assert tracker.updates == []


def test_criterion_line_replace_retry_after_the_write_reports_unchanged() -> None:
    tracker = _Tracker(description=_body(_FIRST, _RENAMED))
    terminal = _run(tracker, "replace_criterion", _SECOND, replacement_line=_RENAMED)
    assert isinstance(terminal, ModelTicketWriteCompleted)
    assert terminal.result.status == "criteria_unchanged"
    assert tracker.updates == []


def test_criterion_line_replace_dry_run_writes_nothing() -> None:
    before = _body(_FIRST, _SECOND)
    tracker = _Tracker(description=before)
    terminal = _run(tracker, "remove_criterion", _SECOND, dry_run=True)
    assert isinstance(terminal, ModelTicketWriteCompleted)
    assert terminal.result.status == "dry_run"
    assert tracker.updates == []
    assert tracker.description == before


@pytest.mark.parametrize(
    "fields",
    [
        {"operation": "replace_criterion", "criterion_line": _SECOND},
        {"operation": "remove_criterion", "criterion_line": "not a criterion"},
        {
            "operation": "remove_criterion",
            "criterion_line": _SECOND,
            "replacement_line": _RENAMED,
        },
        {
            "operation": "replace_criterion",
            "criterion_line": _SECOND,
            "replacement_line": f"{_RENAMED}\n{_FIRST}",
        },
    ],
)
def test_criterion_line_replace_rejects_a_malformed_request(
    fields: dict[str, str],
) -> None:
    with pytest.raises(ValidationError):
        ModelTicketWriteRequest.model_validate(
            {
                "ticket_id": "OMN-91002",
                "correlation_id": uuid4(),
                "idempotency_key": "k",
                "requested_by_lane": "lane-test",
                **fields,
            }
        )


def test_criterion_line_replace_cli_verbs_send_the_lines_without_a_file_ending(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    current, new = tmp_path / "current.txt", tmp_path / "new.txt"
    current.write_bytes(f"{_SECOND}\r\n".encode())
    new.write_bytes(f"{_RENAMED}\n".encode())
    sent: list[ModelTicketWriteRequest] = []

    @contextlib.asynccontextmanager
    async def opened(_: object) -> AsyncIterator[None]:
        yield None

    class Caller:
        def __init__(self, _: object) -> None:
            pass

        async def call_topics(
            self, *, request: ModelTicketWriteRequest, **_: object
        ) -> None:
            sent.append(request)
            raise TimeoutError

    monkeypatch.setattr(ticket_cli, "_open_bus", opened)
    monkeypatch.setattr(ticket_cli, "ScmBusCaller", Caller)
    common = ["OMN-91002", "--line-file", str(current), "--lane", "lane-test"]
    for verb in (
        ["replace-criterion", *common, "--replacement-line-file", str(new)],
        ["remove-criterion", *common],
    ):
        result = CliRunner().invoke(ticket_cli.ticket_group, verb)
        assert result.exit_code == 75, result.output
    replaced, removed = sent
    assert (replaced.operation.value, replaced.criterion_line) == (
        "replace_criterion",
        _SECOND,
    )
    assert replaced.replacement_line == _RENAMED
    assert (removed.operation.value, removed.criterion_line) == (
        "remove_criterion",
        _SECOND,
    )
