# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a part of a split code job is shown, and how a refused part is asked again (OMN-28244 AC9)."""

from __future__ import annotations

import pytest

from omnimarket.models.model_code_job import (
    ModelCodeInterface,
    ModelCodeName,
    ModelCodeNameSize,
)
from omnimarket.models.model_delegation_split_recombine import (
    ModelDelegationSplitRequest,
    ModelDelegationSplitSuccess,
    ModelDelegationSplitUnit,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.code_job import (
    MAX_PART_BASE_CHARS,
    part_prompt,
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


def _name(value: str, *calls: str) -> ModelCodeName:
    return ModelCodeName(
        name=value,
        signature=f"def {value}() -> int:",
        requirement=f"REQUIREMENT-OF-{value}",
        node_kind="compute",
        path="src/m.py",
        calls=calls,
    )


def _units(
    names: tuple[ModelCodeName, ...], limit: int
) -> tuple[ModelDelegationSplitUnit, ...]:
    result = split_code(
        ModelDelegationSplitRequest(
            task_id="job",
            task_class="code_generation",
            size_band="large",
            code_interface=ModelCodeInterface(names=names),
            name_sizes=tuple(
                ModelCodeNameSize(name=item.name, expected_answer_tokens=1)
                for item in names
            ),
            part_size_limit=limit,
        )
    )
    assert isinstance(result, ModelDelegationSplitSuccess)
    return result.units


def _function(name: str, filler: int = 0) -> str:
    body = "".join(f"    value_{i} = {i}\n" for i in range(filler))
    return f"def {name}() -> int:\n{body}    return 0\n"


def _long_module() -> str:
    """Longer than the declared part size; the changed function starts after it."""
    parts = ["from __future__ import annotations\n\nimport os\n"]
    parts.append(_function("far_away_first"))
    number = 0
    while sum(map(len, parts)) <= MAX_PART_BASE_CHARS:
        parts.append(_function(f"filler_{number}", filler=20))
        number += 1
    parts.append(_function("sits_before"))
    parts.append(_function("changed"))
    parts.append(_function("sits_after"))
    return "\n\n".join(parts)


def _module_section(prompt: str) -> str:
    return prompt.partition("THE MODULE src/m.py AS IT IS NOW\n")[2]


def test_part_prompt_context_carries_each_neighbour_requirement() -> None:
    helper, caller = _units((_name("helper"), _name("caller", "helper")), 1)
    assert (
        "- def helper() -> int:\n  requirement: REQUIREMENT-OF-helper\n"
        in caller.source
    )
    assert (
        "- def caller() -> int:\n  requirement: REQUIREMENT-OF-caller\n"
        in helper.source
    )


def test_part_prompt_context_names_every_definition_the_answer_must_hold() -> None:
    both, _ = _units((_name("one"), _name("two", "three"), _name("three")), 2)
    prompt = part_prompt(both, "")
    assert "content MUST define every one of these names: one, two.\n" in prompt


def test_part_prompt_context_shows_the_module_around_the_changed_function() -> None:
    base = _long_module()
    assert base.index("def changed(") > MAX_PART_BASE_CHARS
    changed = _units((_name("changed"), _name("added")), 1)[0]
    shown = _module_section(part_prompt(changed, base))
    assert "def changed() -> int:" in shown
    assert "def sits_before() -> int:" in shown
    assert "def sits_after() -> int:" in shown
    assert "import os\n" in shown
    code, marker, left_out = shown.partition("NOT SHOWN")
    assert marker
    assert "far_away_first" in left_out
    assert "def far_away_first(" not in code
    assert len(code) <= MAX_PART_BASE_CHARS + len("```python\n```\n")


def test_part_prompt_context_shows_a_short_module_whole() -> None:
    base = _function("changed") + "\n\n" + _function("other")
    changed = _units((_name("changed"), _name("added")), 1)[0]
    shown = _module_section(part_prompt(changed, base))
    assert base in shown
    assert "NOT SHOWN" not in shown


def test_part_prompt_context_asks_only_the_short_part_again_with_the_name() -> None:
    names = (_name("one"), _name("two"), _name("three"), _name("four"))
    units = _units(names, 2)
    record = ModelCodeJobRecord.model_construct(
        split=ModelCodeJobSplit(status="split", planned_at_ms=0),
        join=None,
    )
    record.split.parts = [
        ModelCodeJobPart(
            unit_id=u.unit_id,
            node_kind=u.node_kind,
            path=u.path,
            owned_names=u.owned_names,
            expected_answer_tokens=2,
        )
        for u in units
    ]
    answers = [("one", "two"), ("three",), ("three", "four")]
    prompts: list[str] = []

    def ask(prompt: str) -> tuple[int, int, ModelTurnReply]:
        written = answers[len(prompts)]
        prompts.append(prompt)
        content = "\n\n".join(_function(name) for name in written)
        action = ModelCodeEditAction(
            tool=EnumCodeEditTool.WRITE, file_path="src/m.py", content=content
        )
        reply = ModelTurnReply(run_id="r", ok=True, actions=(action,))
        return len(prompts), 0, reply

    joined = run_code_parts(
        ModelCodeInterface(names=names),
        "job",
        units,
        {"src/m.py": ""},
        record,
        ask,
    )
    assert joined.status == "joined"
    assert len(prompts) == 3
    feedback = prompts[2].partition("YOUR PREVIOUS ANSWER WAS REFUSED\n")[2]
    assert "- missing_name: four\n" in feedback
    assert "content MUST define every one of these names: three, four.\n" in prompts[2]


def test_part_prompt_context_carries_every_neighbour_requirement() -> None:
    hub = _units((_name("one"), _name("two"), _name("hub", "one", "two")), 1)[2]
    for name in ("one", "two"):
        assert f"- def {name}() -> int:\n  requirement: REQUIREMENT-OF-{name}\n" in (
            hub.source
        )


def test_part_prompt_context_names_all_of_three_definitions() -> None:
    names = (_name("one"), _name("two"), _name("three"), _name("four"))
    unit = _units(names, 3)[0]
    prompt = part_prompt(unit, "")
    assert "content MUST define every one of these names: one, two, three.\n" in prompt


def test_part_prompt_context_shows_the_surroundings_of_each_changed_function() -> None:
    base = _function("changed_first") + "\n\n" + _long_module()
    names = (_name("changed_first"), _name("changed"), _name("added"))
    unit = _units(names, 2)[0]
    shown = _module_section(part_prompt(unit, base))
    assert "def changed_first() -> int:" in shown
    assert "def changed() -> int:" in shown
    assert "def sits_after() -> int:" in shown
