# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex scm pr-create`` opens a change of a lower class as a labelled draft (OMN-27100)."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from omnimarket.handlers.scm.scm_ready_place import (
    label_waiting,
    opens_ready,
    waiting_label,
)
from omnimarket.models.scm import ModelScmTerminal
from omnimarket.models.scm.model_scm_command import ModelScmBusReceipt
from omnimarket.nodes.node_landing_ready_limit_effect.protocols.protocol_ready_limit_ports import (
    ReadyLimitReadError,
)
from tests.nodes.node_landing_ready_limit_effect.support import (
    FIRST,
    LABEL,
    REPO,
    REST,
    Ports,
    settings,
)

pytestmark = pytest.mark.unit

TARGET = f"OmniNode-ai/{REPO}"
HEAD = "a" * 40


def _fields(ticket: str, **more: Any) -> dict[str, Any]:
    return {"title": f"fix({ticket}): synthetic", "draft": None, **more}


def test_only_a_class_that_opens_ready_does() -> None:
    ports = Ports([], config=settings())
    assert waiting_label(TARGET, _fields(FIRST), None, ports) == ""
    assert waiting_label(TARGET, _fields(REST), None, ports) == LABEL
    assert waiting_label(TARGET, _fields(REST, draft=False), None, ports) == LABEL


def test_a_callers_own_draft_gets_no_label() -> None:
    ports = Ports([], config=settings())
    assert waiting_label(TARGET, _fields(REST, draft=True), None, ports) == ""


def test_a_record_that_does_not_act_and_an_unlimited_repository_change_nothing() -> (
    None
):
    ports = Ports([], config=settings(act=False))
    assert waiting_label(TARGET, _fields(REST), None, ports) == ""
    ports = Ports([], config=settings())
    assert waiting_label("OmniNode-ai/other-repo", _fields(REST), None, ports) == ""


def test_a_ticket_that_is_not_read_opens_as_asked_and_says_so(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(ReadyLimitReadError):
        opens_ready("OMN-99", settings(), Ports([]))
    ports = Ports([], config=settings())
    assert waiting_label(TARGET, _fields("OMN-99"), None, ports) == ""
    assert "ready limit not applied" in capsys.readouterr().err


def _opened(**result: Any) -> ModelScmTerminal:
    return ModelScmTerminal(
        receipt=ModelScmBusReceipt(
            correlation_id=uuid4(),
            command_topic="synthetic.command",
            command_envelope_id=uuid4(),
            terminal_topic="synthetic.terminal",
        ),
        failed=False,
        payload={"result": result},
    )


def test_the_opened_draft_is_labelled_at_its_head() -> None:
    ports = Ports([])
    label_waiting(TARGET, LABEL, _opened(pr_number=7, head_sha=HEAD), ports)
    assert ports.writes == [("label", 7, HEAD, LABEL)]


@pytest.mark.parametrize("result", [{"pr_number": 7, "head_sha": HEAD}, {}])
def test_a_draft_left_without_its_label_is_said(
    result: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    label_waiting(TARGET, LABEL, _opened(**result), Ports([], fails="label"))
    assert "WITHOUT the label" in capsys.readouterr().err
