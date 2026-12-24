# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A code job is split by node kind and then by named function (OMN-28244 AC2)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from omnimarket.models.model_code_job import (
    ModelCodeInterface,
    ModelCodeName,
    ModelCodeNameSize,
)
from omnimarket.models.model_delegation_split_recombine import (
    ModelDelegationSplitRequest,
    ModelDelegationSplitSuccess,
    ModelNotDecomposable,
)
from omnimarket.nodes.node_delegation_split_compute import HandlerDelegationSplit

pytestmark = pytest.mark.unit


def name(
    value: str,
    kind: str = "compute",
    calls: tuple[str, ...] = (),
    path: str = "src/m.py",
) -> ModelCodeName:
    return ModelCodeName(
        name=value,
        signature=f"def {value}() -> None:",
        requirement=f"REQUIREMENT-OF-{value}",
        node_kind=kind,
        path=path,
        calls=calls,
    )


def split(
    names: tuple[ModelCodeName, ...], *, limit: int | None, each: int = 10
) -> ModelDelegationSplitSuccess | ModelNotDecomposable:
    return HandlerDelegationSplit().handle(
        ModelDelegationSplitRequest(
            task_id="job",
            task_class="code_generation",
            size_band="large",
            code_interface=ModelCodeInterface(summary="the change", names=names),
            name_sizes=tuple(
                ModelCodeNameSize(name=item.name, expected_answer_tokens=each)
                for item in names
            ),
            part_size_limit=limit,
        )
    )


def test_code_generation_split_goes_by_node_kind_first() -> None:
    result = split(
        (
            name("decide"),
            name("write", "effect", path="src/e.py"),
            name("score"),
        ),
        limit=1000,
    )
    assert isinstance(result, ModelDelegationSplitSuccess)
    assert [(u.node_kind, u.owned_names) for u in result.units] == [
        ("compute", ("decide", "score")),
        ("effect", ("write",)),
    ]
    assert [u.position for u in result.units] == [0, 1]
    assert [u.unit_id for u in result.units] == ["job:0", "job:1"]


def test_code_generation_split_then_goes_by_named_function_up_to_the_limit() -> None:
    names = tuple(name(n) for n in ("a", "b", "c", "d", "e"))
    result = split(names, limit=25)
    assert isinstance(result, ModelDelegationSplitSuccess)
    assert [u.owned_names for u in result.units] == [("a", "b"), ("c", "d"), ("e",)]
    one_each = split(names, limit=1)
    assert isinstance(one_each, ModelDelegationSplitSuccess)
    assert [u.owned_names for u in one_each.units] == [(n.name,) for n in names]


def test_code_generation_split_part_carries_only_its_names_and_neighbour_contracts() -> (
    None
):
    result = split(
        (
            name("helper"),
            name("caller", calls=("helper",)),
            name("unrelated"),
        ),
        limit=10,
    )
    assert isinstance(result, ModelDelegationSplitSuccess)
    helper, caller, unrelated = result.units
    assert helper.neighbour_contracts == ("def caller() -> None:",)
    assert caller.neighbour_contracts == ("def helper() -> None:",)
    assert unrelated.neighbour_contracts == ()
    assert "REQUIREMENT-OF-caller" in caller.source
    assert "def helper() -> None:" in caller.source
    assert "REQUIREMENT-OF-helper" not in caller.source
    assert "unrelated" not in caller.source
    assert caller.path == "src/m.py"


def test_code_generation_split_keeps_one_part_to_one_module() -> None:
    result = split((name("a"), name("b", path="src/n.py")), limit=1000)
    assert isinstance(result, ModelDelegationSplitSuccess)
    assert [u.path for u in result.units] == ["src/m.py", "src/n.py"]


@pytest.mark.parametrize(
    ("names", "limit"),
    [((name("only"),), 1), ((name("a"), name("b")), 1000)],
    ids=["one-name", "everything-fits-one-part"],
)
def test_code_generation_split_with_fewer_than_two_parts_is_not_decomposable(
    names: tuple[ModelCodeName, ...], limit: int
) -> None:
    result = split(names, limit=limit)
    assert isinstance(result, ModelNotDecomposable)
    assert result.reason == "no_split_boundary"


def test_code_generation_split_without_a_limit_is_not_decomposable() -> None:
    result = split((name("a"), name("b")), limit=None)
    assert isinstance(result, ModelNotDecomposable)
    assert result.reason == "no_split_boundary"


def test_code_generation_split_refuses_sizes_for_other_names() -> None:
    with pytest.raises(ValidationError, match="size every declared name"):
        ModelDelegationSplitRequest(
            task_id="job",
            task_class="code_generation",
            size_band="large",
            code_interface=ModelCodeInterface(names=(name("a"),)),
        )
