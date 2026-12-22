# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Swarm roots, parent-tied agent ids and narrowing-only handoff tokens."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.models.broker_acl import (
    EnumAclOperation,
    EnumAclPattern,
    EnumAclResourceType,
    ModelBrokerAclGrant,
)
from omnimarket.models.swarm_custody import (
    EnumSwarmCustodyRefusal,
    ModelHandoffToken,
    ModelSwarmAgent,
    ModelSwarmRoot,
    derive_agent_id,
)
from omnimarket.nodes.node_swarm_custody_compute import NodeSwarmCustodyCompute
from omnimarket.nodes.node_swarm_custody_compute.models.model_swarm_custody_request import (
    ModelSwarmCustodyRequest,
)
from omnimarket.nodes.node_swarm_custody_compute.models.model_swarm_custody_result import (
    ModelSwarmCustodyResult,
)
from tests.runtime_local_compat import RuntimeLocal

NOW = datetime(2030, 1, 1, tzinfo=UTC)
LATER = NOW + timedelta(hours=8)
CONTRACT_DOC = (
    Path(__file__).parents[3]
    / "src/omnimarket/nodes/node_swarm_custody_compute/narrowing_token.yaml"
)


def _grant(
    name: str,
    pattern: EnumAclPattern = EnumAclPattern.LITERAL,
    operation: EnumAclOperation = EnumAclOperation.WRITE,
) -> ModelBrokerAclGrant:
    return ModelBrokerAclGrant(
        resource_type=EnumAclResourceType.TOPIC,
        pattern=pattern,
        name=name,
        operation=operation,
    )


WIDE = _grant("onex.cmd.", EnumAclPattern.PREFIXED)


def _root_fields() -> dict[str, Any]:
    return {
        "launcher": "orchestrator",
        "purpose": "test swarm",
        "tenant": "tenant-a",
        "budget_lane_hours": Decimal(10),
        "expires_at": LATER,
    }


def _root(**overrides: Any) -> ModelSwarmRoot:
    return ModelSwarmRoot(**{**_root_fields(), "scope": (WIDE,), **overrides})


def _agent(parent_id: Any, name: str) -> ModelSwarmAgent:
    return ModelSwarmAgent(
        name=name, parent_id=parent_id, agent_id=derive_agent_id(parent_id, name)
    )


def _token(agent: ModelSwarmAgent, **overrides: Any) -> ModelHandoffToken:
    fields: dict[str, Any] = {
        "agent_id": agent.agent_id,
        "parent_id": agent.parent_id,
        "scope": (WIDE,),
        "budget_lane_hours": Decimal(4),
        "expires_at": LATER,
    }
    return ModelHandoffToken(**{**fields, **overrides})


def _evaluate(
    root: ModelSwarmRoot,
    agents: tuple[ModelSwarmAgent, ...] = (),
    tokens: tuple[ModelHandoffToken, ...] = (),
    as_of: datetime = NOW,
) -> ModelSwarmCustodyResult:
    return NodeSwarmCustodyCompute().handle(
        ModelSwarmCustodyRequest(root=root, agents=agents, tokens=tokens, as_of=as_of)
    )


def _codes(result: ModelSwarmCustodyResult) -> list[EnumSwarmCustodyRefusal]:
    return [refusal.code for refusal in result.refusals]


@pytest.mark.parametrize(
    "missing", ["launcher", "purpose", "tenant", "budget_lane_hours", "expires_at"]
)
def test_swarm_root_fields_each_is_required(missing: str) -> None:
    fields = _root_fields()
    del fields[missing]
    with pytest.raises(ValidationError, match=missing):
        ModelSwarmRoot(**fields)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("launcher", "  "),
        ("purpose", ""),
        ("tenant", ""),
        ("budget_lane_hours", Decimal(0)),
        ("budget_lane_hours", Decimal("Infinity")),
        ("expires_at", datetime(2030, 1, 2)),
    ],
)
def test_swarm_root_fields_refuse_empty_values(name: str, value: object) -> None:
    with pytest.raises(ValidationError, match=name):
        _root(**{name: value})


def test_swarm_root_fields_complete_root_holds_no_scope_by_default() -> None:
    root = ModelSwarmRoot(**_root_fields())
    assert root.scope == ()
    assert root.root_id == ModelSwarmRoot(**_root_fields()).root_id
    assert root.root_id != _root(tenant="tenant-b").root_id


def test_swarm_root_fields_request_survives_the_wire() -> None:
    root = _root()
    child = _agent(root.root_id, "child")
    request = ModelSwarmCustodyRequest(
        root=root, agents=(child,), tokens=(_token(child),), as_of=NOW
    )
    assert ModelSwarmCustodyRequest.model_validate_json(request.model_dump_json()) == (
        request
    )


def test_swarm_root_fields_expired_root_admits_nothing() -> None:
    root = _root()
    result = _evaluate(root, (_agent(root.root_id, "a"),), as_of=LATER)
    assert result.admitted_agent_ids == ()
    assert _codes(result) == [EnumSwarmCustodyRefusal.ROOT_EXPIRED]


def test_agent_id_parent_tree_is_admitted_in_any_order() -> None:
    root = _root()
    child = _agent(root.root_id, "child")
    grandchild = _agent(child.agent_id, "grandchild")
    result = _evaluate(root, (grandchild, child))
    assert result.admitted_agent_ids == (child.agent_id, grandchild.agent_id)
    assert result.refusals == ()


def test_agent_id_parent_unknown_is_refused_with_its_descendants() -> None:
    orphan = _agent(uuid4(), "orphan")
    below = _agent(orphan.agent_id, "below")
    result = _evaluate(_root(), (orphan, below))
    assert result.admitted_agent_ids == ()
    assert _codes(result) == [EnumSwarmCustodyRefusal.UNKNOWN_PARENT] * 2


def test_agent_id_parent_that_does_not_derive_the_id_is_refused() -> None:
    root = _root()
    child = _agent(root.root_id, "child")
    moved = ModelSwarmAgent(
        name="moved",
        parent_id=child.agent_id,
        agent_id=derive_agent_id(root.root_id, "moved"),
    )
    result = _evaluate(root, (child, moved))
    assert result.admitted_agent_ids == (child.agent_id,)
    assert _codes(result) == [EnumSwarmCustodyRefusal.AGENT_ID_MISMATCH]


def test_agent_id_parent_duplicate_agent_is_refused() -> None:
    root = _root()
    child = _agent(root.root_id, "child")
    result = _evaluate(root, (child, child))
    assert result.admitted_agent_ids == (child.agent_id,)
    assert _codes(result) == [EnumSwarmCustodyRefusal.DUPLICATE_AGENT]


def test_handoff_only_narrows_accepts_equal_or_narrower() -> None:
    root = _root()
    child = _agent(root.root_id, "child")
    grandchild = _agent(child.agent_id, "grandchild")
    tokens = (
        _token(grandchild, scope=(_grant("onex.cmd.a.v1"),), budget_lane_hours=1),
        _token(child),
    )
    result = _evaluate(root, (child, grandchild), tokens)
    assert result.refusals == ()
    assert result.accepted_token_agent_ids == (child.agent_id, grandchild.agent_id)


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        (
            {"scope": (_grant("onex.", EnumAclPattern.PREFIXED),)},
            EnumSwarmCustodyRefusal.SCOPE_WIDENED,
        ),
        (
            {"scope": (_grant("onex.cmd.a.v1", operation=EnumAclOperation.READ),)},
            EnumSwarmCustodyRefusal.SCOPE_WIDENED,
        ),
        (
            {"budget_lane_hours": Decimal("10.5")},
            EnumSwarmCustodyRefusal.BUDGET_WIDENED,
        ),
        (
            {"expires_at": LATER + timedelta(seconds=1)},
            EnumSwarmCustodyRefusal.EXPIRY_WIDENED,
        ),
    ],
)
def test_handoff_only_narrows_refuses_widening(
    overrides: dict[str, Any], code: EnumSwarmCustodyRefusal
) -> None:
    root = _root()
    child = _agent(root.root_id, "child")
    result = _evaluate(root, (child,), (_token(child, **overrides),))
    assert result.accepted_token_agent_ids == ()
    assert _codes(result) == [code]


def test_handoff_only_narrows_star_name_is_not_covered_by_a_prefix() -> None:
    root = _root(scope=(_grant("*", EnumAclPattern.PREFIXED),))
    child = _agent(root.root_id, "child")
    result = _evaluate(root, (child,), (_token(child, scope=(_grant("*"),)),))
    assert _codes(result) == [EnumSwarmCustodyRefusal.SCOPE_WIDENED]


def test_handoff_only_narrows_against_the_parent_token_not_the_root() -> None:
    root = _root()
    child = _agent(root.root_id, "child")
    grandchild = _agent(child.agent_id, "grandchild")
    narrow = _token(child, scope=(_grant("onex.cmd.a.v1"),), budget_lane_hours=2)
    result = _evaluate(root, (child, grandchild), (narrow, _token(grandchild)))
    assert result.accepted_token_agent_ids == (child.agent_id,)
    assert _codes(result) == [
        EnumSwarmCustodyRefusal.SCOPE_WIDENED,
        EnumSwarmCustodyRefusal.BUDGET_WIDENED,
    ]


def test_handoff_only_narrows_sibling_budgets_share_the_parent_budget() -> None:
    root = _root()
    first, second = _agent(root.root_id, "a"), _agent(root.root_id, "b")
    tokens = (
        _token(first, budget_lane_hours=6),
        _token(second, budget_lane_hours=6),
    )
    result = _evaluate(root, (first, second), tokens)
    assert result.accepted_token_agent_ids == (first.agent_id,)
    assert _codes(result) == [EnumSwarmCustodyRefusal.BUDGET_WIDENED]


def test_handoff_only_narrows_refuses_a_holder_without_a_parent_token() -> None:
    root = _root()
    child = _agent(root.root_id, "child")
    grandchild = _agent(child.agent_id, "grandchild")
    result = _evaluate(root, (child, grandchild), (_token(grandchild),))
    assert _codes(result) == [EnumSwarmCustodyRefusal.PARENT_HOLDS_NO_TOKEN]


def test_handoff_only_narrows_refuses_wrong_issuer_unknown_and_second_token() -> None:
    root = _root()
    child = _agent(root.root_id, "child")
    stranger = _agent(root.root_id, "stranger")
    result = _evaluate(
        root,
        (child,),
        (_token(child, parent_id=uuid4()), _token(stranger)),
    )
    assert result.accepted_token_agent_ids == ()
    assert sorted(_codes(result)) == sorted(
        [EnumSwarmCustodyRefusal.WRONG_ISSUER, EnumSwarmCustodyRefusal.UNKNOWN_AGENT]
    )
    twice = _evaluate(root, (child,), (_token(child), _token(child)))
    assert _codes(twice) == [EnumSwarmCustodyRefusal.DUPLICATE_TOKEN]


@pytest.mark.asyncio
async def test_golden_chain_request_ends_on_the_completed_topic(
    tmp_path: Path,
) -> None:
    contract_path = CONTRACT_DOC.with_name("contract.yaml")
    contract = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    completed = "onex.evt.omnimarket.swarm-custody-completed.v1"
    assert contract["terminal_event"] == completed
    assert contract["event_bus"]["publish_topics"] == [completed]

    root = _root()
    child = _agent(root.root_id, "child")
    request = ModelSwarmCustodyRequest(
        root=root, agents=(child,), tokens=(_token(child),), as_of=NOW
    )
    input_path = tmp_path / "request.json"
    input_path.write_text(request.model_dump_json(), encoding="utf-8")
    runtime = RuntimeLocal(
        workflow_path=contract_path,
        input_path=input_path,
        state_root=tmp_path / "state",
        backend_overrides={"event_bus": "inmemory"},
        timeout=10,
    )
    await runtime.run_async()
    result = runtime.handler_result
    assert isinstance(result, ModelSwarmCustodyResult)
    assert result.accepted_token_agent_ids == (child.agent_id,)
    assert result.refusals == ()


def test_narrowing_token_contract_names_a_source_for_every_field() -> None:
    """Every field of the three records has a non-empty source and a declared phase."""
    contract = yaml.safe_load(CONTRACT_DOC.read_text(encoding="utf-8"))
    for model in (ModelSwarmRoot, ModelSwarmAgent, ModelHandoffToken):
        rows = contract["records"][model.__name__]
        expected = set(model.model_fields)
        if model is ModelSwarmRoot:
            expected.add("root_id")  # derived, so a property and not a field
        assert set(rows) == expected, model.__name__
        for name, row in rows.items():
            assert row["source"].strip(), name
            assert row["phase"] in contract["phases"], name
