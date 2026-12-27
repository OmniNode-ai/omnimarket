# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A joined split code job leaves no name undefined, and keeps the time of a part's first call (OMN-28483)."""

from __future__ import annotations

import ast
from collections.abc import Callable
from typing import cast

import pytest

from omnimarket.models.model_code_job import (
    ModelCodeInterface,
    ModelCodeName,
    ModelCodeNameSize,
)
from omnimarket.models.model_delegation_split_recombine import (
    ModelDelegationRecombineResult,
    ModelDelegationSplitRequest,
    ModelDelegationSplitSuccess,
    ModelDelegationSplitUnit,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.code_job import (
    run_code_parts,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_code_job_record import (
    ModelCodeJobPart,
    ModelCodeJobRecord,
    ModelCodeJobSplit,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_delegated_code_edit import (
    EnumCodeEditTool,
    ModelCodeEditAction,
    ModelTurnReply,
)
from omnimarket.nodes.node_delegation_split_compute.handlers.code_split import (
    split_code,
)

pytestmark = pytest.mark.unit

PATH = "src/m.py"


def _name(value: str, **extra: object) -> ModelCodeName:
    return ModelCodeName.model_validate(
        {
            "name": value,
            "signature": f"def {value}() -> int:",
            "requirement": f"REQUIREMENT-OF-{value}",
            "node_kind": "compute",
            "path": PATH,
            **extra,
        }
    )


def _run(
    names: tuple[ModelCodeName, ...],
    answers: list[str],
    base: str = "",
) -> tuple[ModelDelegationRecombineResult, ModelCodeJobRecord, list[str]]:
    """One part per name; the model's replies are given in call order, at 100, 200, ... ms."""
    interface = ModelCodeInterface(names=names)
    split = split_code(
        ModelDelegationSplitRequest(
            task_id="job",
            task_class="code_generation",
            size_band="large",
            code_interface=interface,
            name_sizes=tuple(
                ModelCodeNameSize(name=item.name, expected_answer_tokens=1)
                for item in names
            ),
            part_size_limit=1,
        )
    )
    assert isinstance(split, ModelDelegationSplitSuccess)
    units: tuple[ModelDelegationSplitUnit, ...] = split.units
    record = ModelCodeJobRecord.model_construct(
        split=ModelCodeJobSplit(status="split", planned_at_ms=0),
    )
    record.split.parts = [
        ModelCodeJobPart(
            unit_id=unit.unit_id,
            node_kind=unit.node_kind,
            path=unit.path,
            owned_names=unit.owned_names,
            expected_answer_tokens=1,
        )
        for unit in units
    ]
    prompts: list[str] = []

    def ask(prompt: str) -> tuple[int, int, ModelTurnReply]:
        content = answers[len(prompts)]
        prompts.append(prompt)
        action = ModelCodeEditAction(
            tool=EnumCodeEditTool.WRITE, file_path=PATH, content=content
        )
        reply = ModelTurnReply(run_id="r", ok=True, actions=(action,))
        return len(prompts), 100 * len(prompts), reply

    joined = run_code_parts(interface, "job", units, {PATH: base}, record, ask)
    return joined, record, prompts


def _feedback(prompt: str) -> str:
    return prompt.partition("YOUR PREVIOUS ANSWER WAS REFUSED\n")[2].partition(
        "\nTHE MODULE"
    )[0]


A_USES_LIMIT = "def a() -> int:\n    return _A_LIMIT\n"
B_PLAIN = "def b() -> int:\n    return 2\n"


def test_undefined_name_is_refused_with_the_part_and_asked_again() -> None:
    joined, record, prompts = _run(
        (_name("a"), _name("b")),
        [A_USES_LIMIT, B_PLAIN, "_A_LIMIT = 1\n\n\n" + A_USES_LIMIT],
    )
    assert [(r.unit_id, r.name, r.reason) for r in record.join.first_refusals] == [
        ("job:0", "_A_LIMIT", "undefined_name")
    ]
    assert len(prompts) == 3
    assert "- undefined_name: _A_LIMIT\n" in _feedback(prompts[2])
    assert joined.status == "joined"
    namespace: dict[str, object] = {}
    exec(joined.modules[0].source, namespace)
    assert cast("Callable[[], int]", namespace["a"])() == 1


def test_undefined_name_is_refused_when_asked_again_and_still_absent() -> None:
    joined, record, _ = _run(
        (_name("a"), _name("b")), [A_USES_LIMIT, B_PLAIN, A_USES_LIMIT]
    )
    assert joined.status == "refused"
    assert joined.modules == ()
    assert [(r.name, r.reason) for r in record.join.refusals] == [
        ("_A_LIMIT", "undefined_name")
    ]


def test_undefined_name_is_refused_only_when_the_change_brings_it() -> None:
    base = (
        "from __future__ import annotations\n\nimport os\n\n\n"
        "def old() -> int:\n    return INJECTED\n"
    )
    content = (
        "def a(x: Unimported) -> int:\n"
        "    local = [item for item in range(3)]\n"
        "    return INJECTED + len(os.sep) + len(local) + len(__name__) + b()\n"
    )
    joined, record, prompts = _run(
        (_name("a"), _name("b")), [content, B_PLAIN], base=base
    )
    assert record.join.first_refusals == ()
    assert joined.status == "joined"
    assert len(prompts) == 2


def test_undefined_name_is_refused_beside_a_missing_one_in_the_same_round() -> None:
    joined, record, prompts = _run(
        (_name("a"), _name("b")),
        [A_USES_LIMIT, "x = 1\n", "_A_LIMIT = 1\n\n\n" + A_USES_LIMIT, B_PLAIN],
    )
    assert sorted((r.name, r.reason) for r in record.join.first_refusals) == [
        ("_A_LIMIT", "undefined_name"),
        ("b", "missing_name"),
    ]
    assert len(prompts) == 4
    assert joined.status == "joined"


def test_declared_constant_is_required() -> None:
    a = _name("a", new_constants=("_A_LIMIT",))
    plain = "def a() -> int:\n    return 1\n"
    joined, record, prompts = _run(
        (a, _name("b")), [plain, B_PLAIN, "_A_LIMIT = 1\n\n\n" + plain]
    )
    assert "content MUST define every one of these names: a, _A_LIMIT.\n" in prompts[0]
    assert [(r.unit_id, r.name, r.reason) for r in record.join.first_refusals] == [
        ("job:0", "_A_LIMIT", "missing_name")
    ]
    assert joined.status == "joined"
    assert "_A_LIMIT" in {
        node.targets[0].id
        for node in ast.parse(joined.modules[0].source).body
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
    }


def test_declared_constant_is_required_to_be_a_distinct_name() -> None:
    with pytest.raises(ValueError, match="unique"):
        ModelCodeInterface(names=(_name("a", new_constants=("b",)), _name("b")))


def test_first_call_time_stays_when_a_part_is_called_again() -> None:
    _, record, _ = _run(
        (_name("a"), _name("b")),
        ["x = 1\n", B_PLAIN, "def a() -> int:\n    return 1\n"],
    )
    first, second = record.split.parts
    assert (first.first_called_at_ms, first.called_at_ms) == (100, 300)
    assert (second.first_called_at_ms, second.called_at_ms) == (200, 200)
