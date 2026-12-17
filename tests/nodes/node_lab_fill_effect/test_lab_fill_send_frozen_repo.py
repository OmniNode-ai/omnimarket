# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The send gate refuses a brief whose repo is ruled no-new-work, naming its destination (OMN-27371)."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_lab_fill_effect.handlers.handler_lab_fill_send_gate import (
    HandlerLabFillSendGate,
)
from omnimarket.nodes.node_lab_fill_effect.models.model_lab_fill_send_gate import (
    EnumLabFillSendVerdict,
    ModelLabFillSendGateRequest,
)

from .fakes import FakeRunner
from .test_lab_fill_send import _request, _sender

pytestmark = pytest.mark.unit


def test_frozen_repo_is_refused_and_names_destination() -> None:
    gate = HandlerLabFillSendGate().handle(
        ModelLabFillSendGateRequest(
            ticket="OMN-9",
            kind="ticket",
            brief="TASK: x",
            host="host_a",
            repo="repo_frozen",
            frozen_repos={"repo_frozen": "dest_node"},
        )
    )
    assert gate.verdict is EnumLabFillSendVerdict.REPO_FROZEN
    assert "dest_node" in gate.detail


def test_frozen_repo_with_patch_only_brief_is_sent() -> None:
    gate = HandlerLabFillSendGate().handle(
        ModelLabFillSendGateRequest(
            ticket="OMN-9",
            kind="ticket",
            brief="TASK: x patch-only=1",
            host="host_a",
            repo="repo_frozen",
            frozen_repos={"repo_frozen": "dest_node"},
        )
    )
    assert gate.verdict is EnumLabFillSendVerdict.SEND


def test_frozen_repo_with_continues_pr_brief_is_sent() -> None:
    gate = HandlerLabFillSendGate().handle(
        ModelLabFillSendGateRequest(
            ticket="OMN-9",
            kind="ticket",
            brief="TASK: x continues-pr=12",
            host="host_a",
            repo="repo_frozen",
            frozen_repos={"repo_frozen": "dest_node"},
        )
    )
    assert gate.verdict is EnumLabFillSendVerdict.SEND


def test_unlisted_repo_is_sent() -> None:
    gate = HandlerLabFillSendGate().handle(
        ModelLabFillSendGateRequest(
            ticket="OMN-9",
            kind="ticket",
            brief="TASK: x",
            host="host_a",
            repo="repo_other",
            frozen_repos={"repo_frozen": "dest_node"},
        )
    )
    assert gate.verdict is EnumLabFillSendVerdict.SEND


def test_empty_frozen_repos_default_is_sent() -> None:
    gate = HandlerLabFillSendGate().handle(
        ModelLabFillSendGateRequest(
            ticket="OMN-9",
            kind="ticket",
            brief="TASK: x",
            host="host_a",
            repo="repo_frozen",
        )
    )
    assert gate.verdict is EnumLabFillSendVerdict.SEND


def test_send_step_refuses_a_frozen_repo_and_launches_nothing(tmp_path: Path) -> None:
    runner = FakeRunner()
    req = _request(tmp_path, host="host_a").model_copy(
        update={"frozen_repos": {"repo_a": "dest_node"}}
    )
    result = _sender(runner).handle(req)
    assert (result.detached, result.skipped) == (False, "repo-frozen")
    assert "dest_node" in result.detail
    assert runner.calls == []
