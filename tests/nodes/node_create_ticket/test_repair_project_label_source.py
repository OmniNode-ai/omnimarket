# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract-routed repair_project takes its label from the policy, not from a constant.

The policy is the ``lane_intake`` row of the core ticket-creation contract. Each test serves the
real handler a copy of that file with the label changed or removed, so a handler that holds the
label as a fixed word, or falls back to one, is told apart from one that reads it.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from omnibase_core.models.errors.model_onex_error import ModelOnexError

from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
)
from omnimarket.nodes.node_create_ticket.handlers import core_ticket_guard
from omnimarket.nodes.node_create_ticket.handlers.handler_ticket_project import (
    HandlerTicketProject,
    LinearTicketProjectGateway,
)

pytestmark = pytest.mark.unit

_NODE_CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_create_ticket/contract.yaml"
)
_CORE_CONTRACT = (
    Path(core_ticket_guard.validator_base.__file__).parent
    / "contracts"
    / core_ticket_guard._CONTRACT_FILE
)
_INVENTED_LABEL = "zorble-quint"


@pytest.fixture
def policy_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[str | None], None]]:
    """Serve the handler a copy of the policy file with the lane-intake label set or removed."""

    def write(label: str | None) -> None:
        data = yaml.safe_load(_CORE_CONTRACT.read_text(encoding="utf-8"))
        rules = (data.get("validation") or data)["rules"]
        [row] = [rule for rule in rules if rule["rule_id"] == "lane_intake"]
        if label is None:
            del row["parameters"]["label"]
        else:
            row["parameters"]["label"] = label
        copy = tmp_path / "contracts" / core_ticket_guard._CONTRACT_FILE
        copy.parent.mkdir(exist_ok=True)
        copy.write_text(yaml.safe_dump(data), encoding="utf-8")
        monkeypatch.setattr(
            core_ticket_guard,
            "validator_base",
            SimpleNamespace(__file__=str(tmp_path / "validator_base.py")),
        )
        core_ticket_guard._core_contract.cache_clear()

    yield write
    core_ticket_guard._core_contract.cache_clear()


def _routed_repair_handler(
    sent: list[tuple[str, dict[str, Any]]],
) -> HandlerTicketProject:
    """The handler contract.yaml names for repair_project, over a recording Linear."""

    def post(query: str, variables: dict[str, Any]) -> dict[str, Any]:
        sent.append((query, variables))
        return {"data": {"issues": {"nodes": [], "pageInfo": {"hasNextPage": False}}}}

    routing = yaml.safe_load(_NODE_CONTRACT.read_text(encoding="utf-8"))
    [entry] = [
        e
        for e in routing["handler_routing"]["handlers"]
        if e["operation"] == EnumTicketOperation.REPAIR_PROJECT.value
    ]
    module = importlib.import_module(entry["handler"]["module"])
    handler = getattr(module, entry["handler"]["name"])(
        LinearTicketProjectGateway(post)
    )
    assert isinstance(handler, HandlerTicketProject)
    return handler


def _repair(*, dry_run: bool) -> ModelCreateTicketRequest:
    return ModelCreateTicketRequest(
        operation=EnumTicketOperation.REPAIR_PROJECT,
        day="2026-11-02",
        from_project="Ready",
        dry_run=dry_run,
    )


@pytest.mark.parametrize("dry_run", [True, False], ids=["dry", "not-dry"])
def test_repair_label_follows_the_policy(
    policy_with: Callable[[str | None], None], dry_run: bool
) -> None:
    policy_with(_INVENTED_LABEL)
    sent: list[tuple[str, dict[str, Any]]] = []
    result = _routed_repair_handler(sent).handle(_repair(dry_run=dry_run))
    assert result.status == ("dry_run" if dry_run else "project_repaired")
    [(_query, variables)] = sent
    assert variables["label"] == _INVENTED_LABEL


@pytest.mark.parametrize("dry_run", [True, False], ids=["dry", "not-dry"])
@pytest.mark.parametrize("label", [None, ""], ids=["absent", "empty"])
def test_repair_label_missing_refuses(
    policy_with: Callable[[str | None], None], label: str | None, dry_run: bool
) -> None:
    policy_with(label)
    sent: list[tuple[str, dict[str, Any]]] = []
    handler = _routed_repair_handler(sent)
    with pytest.raises(ModelOnexError, match=r"parameters\.label"):
        handler.handle(_repair(dry_run=dry_run))
    assert sent == []
