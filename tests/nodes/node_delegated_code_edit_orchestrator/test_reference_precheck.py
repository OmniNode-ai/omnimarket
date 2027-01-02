# SPDX-FileCopyrightText: 2027 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Known-answer admission must precede dispatch on every path."""

from __future__ import annotations

from typing import Never

import pytest

from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
    HandlerDelegatedCodeEditOrchestrator,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_handler_delegated_code_edit_orchestrator import (
    FakePorts,
    _a,
    _reply,
    _request,
)

pytestmark = pytest.mark.unit


def test_undeclared_reference_allows_generation_but_records_no_proof() -> None:
    ports = FakePorts([_reply(1, _a("finish"))])
    request = _request(max_turns=1)
    HandlerDelegatedCodeEditOrchestrator(ports).run(request)
    assert ports.delegate_turns == [1]
    assert ports.receipts[request.correlation_id]["precheck"] == "not_prechecked"


def test_declared_reference_without_green_record_makes_zero_calls() -> None:
    ports = FakePorts([_reply(1, _a("finish"))])
    request = _request(max_turns=1, reference_id="a" * 64)
    HandlerDelegatedCodeEditOrchestrator(ports).run(request)
    assert ports.delegate_turns == []
    assert ports.prompts == []
    assert ports.receipts[request.correlation_id]["precheck"] == "missing_proof"


def test_private_reader_exception_stops_before_dispatch_without_echo() -> None:
    def unreadable(_: object) -> Never:
        raise OSError("private_answer_exception_28992")

    ports = FakePorts([])
    request = _request(max_turns=1, reference_id="b" * 64)
    result = HandlerDelegatedCodeEditOrchestrator(
        ports, reference_reader=unreadable
    ).run(request)
    assert ports.delegate_turns == []
    assert ports.receipts[request.correlation_id]["precheck"] == "missing_proof"
    assert "private_answer_exception_28992" not in repr((result, ports.receipts))
