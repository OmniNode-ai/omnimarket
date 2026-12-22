# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A delegation terminal carries the tenant its run holds (OMN-22221).

The projection writer refuses a terminal with no tenant (OMN-20651). A builder
that holds the run's tenant and does not copy it turns an attributed run into a
refused one. The degraded terminal did that, and so did the local runtime
fallback.
"""

from __future__ import annotations

import ast
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    TERMINAL_CONSTRUCTION_FAILED_REASON,
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationFailed,
)
from tests.unit.delegation.test_unconstructible_terminal_omn18978 import _inputs

_TENANT = "11111111-2222-3333-4444-555555555555"
_SOURCE_ROOT = Path(__file__).parents[3] / "src" / "omnimarket"
_TERMINAL_CLASSES = frozenset(
    {"ModelDelegationResult", "ModelDelegationCompleted", "ModelDelegationFailed"}
)


def _terminal_constructions() -> list[tuple[str, int, set[str | None]]]:
    found: list[tuple[str, int, set[str | None]]] = []
    for path in sorted(_SOURCE_ROOT.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            # ``ModelDelegationResult(...)`` and ``ModelEventEnvelope[...](...)``
            # differ: only a bare or dotted class name is a construction.
            name = getattr(node.func, "id", getattr(node.func, "attr", None))
            if name in _TERMINAL_CLASSES:
                found.append(
                    (
                        str(path.relative_to(_SOURCE_ROOT)),
                        node.lineno,
                        {keyword.arg for keyword in node.keywords},
                    )
                )
    return found


@pytest.mark.unit
def test_degraded_terminal_keeps_the_runs_tenant() -> None:
    inputs = replace(_inputs(uuid4()), tenant_id=_TENANT)

    terminal = HandlerDelegationWorkflow(workflows={})._emit_terminal(inputs)[0]

    assert isinstance(terminal, ModelDelegationFailed)
    assert terminal.terminal_failure_reason == TERMINAL_CONSTRUCTION_FAILED_REASON
    assert terminal.tenant_id == _TENANT


@pytest.mark.unit
def test_every_terminal_construction_declares_its_tenant() -> None:
    constructions = _terminal_constructions()

    assert constructions, "positive control: the scan found no construction at all"
    missing = [
        f"{path}:{line}"
        for path, line, keywords in constructions
        if "tenant_id" not in keywords
    ]
    assert missing == []
