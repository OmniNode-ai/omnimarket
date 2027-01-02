# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28678 AC1: the read-first handler asks the shared comparison of its container.

This file imports nothing that the change adds, so at the merge base it fails for the missing behaviour: the
read-first handler asks no container for any comparison.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.nodes.node_rsd_read_first_effect.handlers import (
    handler_rsd_read_first as read_first,
)
from omnimarket.nodes.node_rsd_read_first_effect.models import (
    ModelReadFirstRequest,
    ModelReadFirstSettings,
)


class _Refusing:
    def handle(self, request: Any) -> Any:
        answer = SimpleNamespace(state="no", reason=f"asked about {request.ticket}")
        return SimpleNamespace(labels=[answer])


class _Container:
    def __init__(self) -> None:
        self.asked: list[str] = []

    def get_service(self, key: type) -> _Refusing:
        self.asked.append(key.__name__)
        return _Refusing()


def test_the_read_first_handler_asks_the_comparison_of_its_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = ModelReadFirstSettings.model_validate(
        {"time_limit_seconds": 60, "allowed_runners": [["uv", "run", "pytest"]]}
    )
    line = "AC1: the step keeps its place"
    criterion = read_first._Criterion("AC1", line, "", ())
    monkeypatch.setattr(read_first, "load_read_first_settings", lambda: settings)
    monkeypatch.setattr(read_first, "_quoted_criteria", lambda *_: [criterion])
    monkeypatch.setattr(read_first, "_default_branch_head", lambda *_: "abc")
    monkeypatch.setattr(read_first, "_refuse_another_repository", lambda *_: None)
    monkeypatch.setattr(read_first, "_git", lambda *_: "a: 1")
    container = _Container()
    monkeypatch.setattr(
        read_first, "build_prior_delivery_container", lambda: container, raising=False
    )
    result = read_first.HandlerRsdReadFirst().handle(
        ModelReadFirstRequest(
            ticket="OMN-1", labels=("AC1",), criteria_file="f", worktree="."
        )
    )
    assert container.asked == ["ProtocolPriorDeliveryComparison"]
    assert result.reason == (
        "AC1: asked about OMN-1, so its pass would not prove the criterion"
    )
