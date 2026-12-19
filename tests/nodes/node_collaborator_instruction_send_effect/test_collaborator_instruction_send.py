# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27637: an unanswered collaborator-instruction MSG reaches the collaborator once, without the operator.

Operator RULING 2026-12-04T20:58:35Z: overnight release or pin instructions go to the collaborator directly when the
operator does not answer. At the merge base no node reads those rows, so every test below fails there (import error).
The fixture rows are shaped like the recorded orchestrator MSG rows.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnimarket.models.model_point_query import ModelPointQuery
from omnimarket.models.model_work_ledger_reader import ModelPointAnswer
from omnimarket.nodes.node_collaborator_instruction_send_effect.handlers.handler_collaborator_instruction_send import (
    DEFAULT_OVERLAY,
    HandlerCollaboratorInstructionSend,
    load_settings,
)
from omnimarket.nodes.node_collaborator_instruction_send_effect.models.model_collaborator_instruction_send import (
    ModelCollaboratorInstructionSendRequest,
    ModelCollaboratorInstructionSendSettings,
)
from omnimarket.nodes.node_collaborator_instruction_send_effect.protocols.protocol_instruction_sender import (
    InMemoryInstructionSender,
)
from omnimarket.nodes.node_collaborator_instruction_send_effect.runtime_collaborator_instruction_send_tick import (
    run_tick,
)
from omnimarket.nodes.node_friction_rollup_tick_effect.protocols.protocol_bus_ledger_appender import (
    InMemoryBusLedgerAppender,
)

pytestmark = pytest.mark.unit

MSG_ID = "2026-12-17T03:00:00Z-orchestrator-swarm"
UNANSWERED = (
    f"2026-12-17T03:00:00Z | MSG | from=orchestrator-swarm | principal=operator-principal-x | id={MSG_ID} "
    "| to=operator | kind=collaborator-instruction | collaborator=release-owner | ticket=OMN-27637 "
    "| Pin the omnimarket image to sha 236d0e3 on cloud dev; the release is built and waiting."
)
OPERATOR_ANSWER = (
    "2026-12-17T03:10:00Z | ACK | from=operator | principal=operator-principal "
    f"| re={MSG_ID} | ticket=OMN-27637 | handled by hand"
)
LATER = datetime(
    2026, 12, 17, 4, 0, 0, tzinfo=UTC
)  # 60 minutes after the row; the window is 30


class Source:
    def __init__(self, lines: list[str]) -> None:
        self.lines = lines
        self.queries: list[ModelPointQuery] = []

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        self.queries.append(query)
        return ModelPointAnswer(lines=tuple(self.lines))


def tick(
    lines: list[str],
    now: datetime = LATER,
    sender: InMemoryInstructionSender | None = None,
) -> tuple[int, list[str], InMemoryInstructionSender, InMemoryBusLedgerAppender]:
    settings = load_settings(DEFAULT_OVERLAY).model_copy(
        update={"collaborators": {"release-owner": "D0RELEASE"}}
    )
    send = sender or InMemoryInstructionSender()
    appender = InMemoryBusLedgerAppender()
    code, _log, _error = run_tick(
        settings,
        HandlerCollaboratorInstructionSend(),
        Source(lines),
        send,
        appender,
        now,
        False,
    )
    reasons = [
        d.reason
        for d in HandlerCollaboratorInstructionSend()
        .handle(_request(lines, now, settings))
        .decisions
    ]
    return code, reasons, send, appender


def _request(
    lines: list[str],
    now: datetime,
    settings: ModelCollaboratorInstructionSendSettings,
) -> ModelCollaboratorInstructionSendRequest:
    return ModelCollaboratorInstructionSendRequest(
        lines=tuple(lines), now=now.strftime("%Y-%m-%dT%H:%M:%SZ"), settings=settings
    )


def test_one_unanswered_row_is_sent_once_and_one_ledger_row_names_the_send() -> None:
    code, _, send, appender = tick([UNANSWERED])
    assert code == 0
    assert len(send.sent) == 1
    channel, text, key = send.sent[0]
    assert channel == "D0RELEASE"
    assert text.startswith("Pin the omnimarket image")
    assert key == f"collaborator-instruction|{MSG_ID}"
    assert len(appender.rows) == 1
    assert f"| sent={MSG_ID} |" in appender.rows[0]
    assert "| STATUS |" in appender.rows[0]


def test_a_second_run_over_the_same_row_sends_nothing() -> None:
    _, _, _, first = tick([UNANSWERED])
    _, reasons, send, again = tick([UNANSWERED, first.rows[0]])
    assert send.sent == []
    assert again.rows == []
    assert reasons == ["already-sent"]


def test_a_row_the_operator_answered_is_never_sent() -> None:
    _, reasons, send, appender = tick([UNANSWERED, OPERATOR_ANSWER])
    assert send.sent == []
    assert appender.rows == []
    assert reasons == ["operator-answered"]


def test_an_answer_from_a_non_operator_principal_does_not_count() -> None:
    forged = OPERATOR_ANSWER.replace(
        "principal=operator-principal", "principal=some-lane"
    )
    _, _, send, _ = tick([UNANSWERED, forged])
    assert len(send.sent) == 1


def test_the_falsifier_row_inside_the_window_is_refused() -> None:
    """The input that must be refused: the operator has had under the declared window."""
    _, reasons, send, appender = tick(
        [UNANSWERED], now=datetime(2026, 12, 17, 3, 10, tzinfo=UTC)
    )
    assert send.sent == []
    assert appender.rows == []
    assert reasons == ["inside-window"]


def test_a_row_naming_an_undeclared_collaborator_is_refused() -> None:
    other = UNANSWERED.replace("collaborator=release-owner", "collaborator=stranger")
    _, reasons, send, _ = tick([other])
    assert send.sent == []
    assert reasons == ["collaborator-not-declared"]


def test_a_row_of_another_kind_is_not_an_instruction() -> None:
    other = UNANSWERED.replace("kind=collaborator-instruction", "kind=question")
    _, _, send, _ = tick([other])
    assert send.sent == []


def test_a_refused_send_writes_no_row_and_fails_the_tick() -> None:
    code, _, _, appender = tick(
        [UNANSWERED], sender=InMemoryInstructionSender(refuse="channel_not_found")
    )
    assert code == 1
    assert appender.rows == []


def test_the_tick_reads_rows_over_the_bus_for_the_three_kinds() -> None:
    settings = load_settings(DEFAULT_OVERLAY)
    source = Source([])
    run_tick(
        settings,
        HandlerCollaboratorInstructionSend(),
        source,
        InMemoryInstructionSender(),
        InMemoryBusLedgerAppender(),
        LATER,
        False,
    )
    assert [q.kinds for q in source.queries] == [("MSG",), ("MSG", "ACK"), ("STATUS",)]


def test_the_handler_plans_one_send_for_the_unanswered_row_and_none_once_answered() -> (
    None
):
    settings = load_settings(DEFAULT_OVERLAY).model_copy(
        update={"collaborators": {"release-owner": "D0RELEASE"}}
    )
    handler = HandlerCollaboratorInstructionSend()
    due = handler.handle(_request([UNANSWERED], LATER, settings))
    assert [s.instruction_id for s in due.sends] == [MSG_ID]
    answered = handler.handle(_request([UNANSWERED, OPERATOR_ANSWER], LATER, settings))
    assert answered.sends == ()
