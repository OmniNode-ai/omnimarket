# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A join is refused for what only its members together show: existing names and cycles (OMN-28784)."""

from __future__ import annotations

import importlib
from typing import Any

import pytest

from tests.nodes.node_node_frame_compute.join_support import (
    ENUMS,
    ENUMS_MODULE,
    MODELS,
    NODE,
    classes_of,
    join_declared,
    join_request,
    layout_of,
    layout_request,
)

_EXTRA = "src/omnimarket/models/model_bed_toy_extra.py"


def _refused(request: dict[str, Any], parameter: str, reason: str) -> None:
    result = join_declared(request)

    assert result.files == ()
    assert [(item.parameter, item.reason) for item in result.refusals] == [
        (parameter, reason)
    ]


def _replaced(*layouts: tuple[int, dict[str, Any]]) -> dict[str, Any]:
    """The watering join with the layout of some members replaced."""
    request = join_request()
    for index, layout in layouts:
        request["members"][index]["layout"] = layout
    return request


def test_joined_frames_are_refused_for_an_existing_enum_with_another_value() -> None:
    other = [
        (text.replace('"bean"', '"pea"'), name) if name == "EnumCrop" else (text, name)
        for text, name in classes_of(3)
    ]

    _refused(
        _replaced((3, layout_request(3, classes=other))),
        f"{ENUMS_MODULE}.EnumCrop",
        "an existing name that differs from the class written there (members 0, 3)",
    )


def test_joined_frames_are_refused_for_an_existing_name_the_file_lacks() -> None:
    soil = ('class EnumSoil(StrEnum):\n    CLAY = "clay"\n', "EnumSoil")
    note = (
        "class ModelBedNote(BaseModel):\n"
        "    text: str\n    echo: EnumWaterReason\n    soil: EnumSoil | None\n",
        "ModelBedNote",
    )
    classes = [soil, *[item for item in classes_of(3) if item[1] != "ModelBedNote"]]
    layout = layout_request(
        3,
        classes=[*classes, note],
        existing=[("EnumCrop", ENUMS_MODULE), ("EnumSoil", ENUMS_MODULE)],
        answer="return ModelBedNote(text=reading.bed, echo=admission.reason, soil=None)\n",
    )

    _refused(
        _replaced((3, layout)),
        f"{ENUMS_MODULE}.EnumSoil",
        "an existing name the written module does not define (members 0, 3)",
    )


def test_joined_frames_are_refused_for_an_existing_name_of_the_node_itself() -> None:
    module = f"omnimarket.nodes.{NODE}.handlers"
    soil = ('class EnumSoil(StrEnum):\n    CLAY = "clay"\n', "EnumSoil")
    note = (
        "class ModelBedNote(BaseModel):\n"
        "    text: str\n    echo: EnumWaterReason\n    soil: EnumSoil | None\n",
        "ModelBedNote",
    )
    classes = [soil, *[item for item in classes_of(3) if item[1] != "ModelBedNote"]]
    layout = layout_request(
        3,
        classes=[*classes, note],
        existing=[("EnumCrop", ENUMS_MODULE), ("EnumSoil", module)],
        answer=(
            "return ModelBedNote(text=reading.bed, echo=admission.reason, soil=None)\n"
        ),
    )

    _refused(
        _replaced((3, layout)),
        f"{module}.EnumSoil",
        "an existing name the written module does not define (member 3)",
    )


def test_joined_frames_are_refused_for_an_existing_name_taken_elsewhere() -> None:
    layout = layout_request(3, existing=[("EnumCrop", "omnimarket.enums.enum_other")])

    result = join_declared(_replaced((3, layout)))

    assert result.files == ()
    assert [(i.parameter, i.reason) for i in result.refusals] == [
        ("EnumCrop", "a name one member imports and one defines (members 0, 3)")
    ]


def _cycle(*members: dict[str, Any]) -> dict[str, Any]:
    request = join_request()
    request["members"] = [
        {"operation": f"op{number}", "primary": number == 0, "layout": layout}
        for number, layout in enumerate(members)
    ]
    paths = {
        item["path"]
        for layout in members
        for item in [*layout["types_files"], *layout["protocol_files"]]
    }
    request["docstrings"] = [{"path": p, "docstring": "Text."} for p in sorted(paths)]
    return request


def test_joined_frames_are_refused_for_an_import_cycle_of_the_joined_files() -> None:
    first = layout_request(
        0,
        files={
            ENUMS: ["EnumCrop", "EnumWaterReason"],
            _EXTRA: ["ModelBedRule"],
            MODELS: [
                "ModelBedReading",
                "ModelBedPlan",
                "ModelBedPlanComputeRequest",
                "ModelBedPlanComputeResult",
            ],
        },
    )
    second = layout_request(
        2,
        files={
            ENUMS: ["EnumWaterReason"],
            MODELS: ["ModelBedPlan", "ModelBedApplyComputeRequest"],
            _EXTRA: ["ModelBedApplyComputeResult"],
        },
    )

    result = join_declared(_cycle(first, second))

    assert result.files == ()
    (refusal,) = result.refusals
    assert refusal.reason == "an import cycle of the joined files (members 0, 1)"
    assert refusal.parameter in {MODELS, _EXTRA}


def test_joined_frames_are_refused_for_a_cycle_through_an_existing_import() -> None:
    soil = ('class EnumSoil(StrEnum):\n    CLAY = "clay"\n', "EnumSoil")
    kinds = "src/omnimarket/models/model_soil_kinds.py"
    kinds_module = "omnimarket.models.model_soil_kinds"
    records = "src/omnimarket/models/model_soil.py"
    left = layout_of(
        "LeftSoilCompute",
        "LeftSoil",
        "pick_left",
        "left: ModelLeft",
        "ModelLeft",
        [soil, ("class ModelLeft(BaseModel):\n    x: int\n", "ModelLeft")],
        "return left\n",
        files={
            kinds: ["EnumSoil", "ModelLeftSoilComputeResult"],
            records: ["ModelLeft", "ModelLeftSoilComputeRequest"],
        },
    )
    right = layout_of(
        "RightSoilCompute",
        "RightSoil",
        "pick_right",
        "right: ModelRight",
        "ModelRight",
        [soil, ("class ModelRight(BaseModel):\n    soil: EnumSoil\n", "ModelRight")],
        "return right\n",
        files={
            records: [
                "ModelRight",
                "ModelRightSoilComputeRequest",
                "ModelRightSoilComputeResult",
            ]
        },
        existing=[("EnumSoil", kinds_module)],
    )

    result = join_declared(_cycle(left, right))

    assert result.files == ()
    (refusal,) = result.refusals
    assert refusal.reason == "an import cycle of the joined files (members 0, 1)"
    assert refusal.parameter in {kinds, records}


def test_joined_frames_are_refused_for_a_class_named_before_it_stands() -> None:
    soil = ('class EnumSoil(StrEnum):\n    CLAY = "clay"\n', "EnumSoil")
    records = "src/omnimarket/models/model_soil.py"
    early = layout_of(
        "EarlySoilCompute",
        "EarlySoil",
        "pick_early",
        "early: ModelEarly",
        "ModelEarly",
        [soil, ("class ModelEarly(BaseModel):\n    soil: EnumSoil\n", "ModelEarly")],
        "return early\n",
        files={
            records: [
                "ModelEarly",
                "ModelEarlySoilComputeRequest",
                "ModelEarlySoilComputeResult",
            ]
        },
        existing=[("EnumSoil", "omnimarket.models.model_soil")],
    )
    late = layout_of(
        "LateSoilCompute",
        "LateSoil",
        "pick_late",
        "soil: EnumSoil",
        "EnumSoil",
        [soil],
        "return soil\n",
        files={
            records: [
                "EnumSoil",
                "ModelLateSoilComputeRequest",
                "ModelLateSoilComputeResult",
            ]
        },
    )

    result = join_declared(_cycle(early, late))

    assert result.files == ()
    assert [(item.parameter, item.reason) for item in result.refusals] == [
        ("EnumSoil", "a class named before it stands (members 0, 1)")
    ]


def _part(position: int, path: str, name: str, digest: str) -> Any:
    model = importlib.import_module(
        "omnimarket.nodes.node_node_frame_compute.models.model_node_frame_join"
    ).ModelFrameJoinPart
    return model(position=position, path=path, name=name, digest=digest)


def _handler_module() -> Any:
    return importlib.import_module(
        "omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_join"
    )


@pytest.mark.parametrize(
    ("later", "name", "path", "reason"),
    [
        (
            [(2, "a.py", "Zed", "9")],
            "Zed",
            "a.py",
            "one class name with two texts (members 1, 2)",
        ),
        (
            [(2, "c.py", "Zed", "1")],
            "Zed",
            "c.py",
            "one class at two places: a.py and c.py (members 1, 2)",
        ),
        (
            [(2, "c.py", "Zed", "9")],
            "Zed",
            "c.py",
            "one class at two places: a.py and c.py (members 1, 2)",
        ),
        (
            [(0, "a.py", "Zed", "9")],
            "Zed",
            "a.py",
            "one class name with two texts (members 0, 1)",
        ),
        (
            [(2, "b.py", "Bee", "8"), (3, "c.py", "Zed", "1")],
            "Bee",
            "b.py",
            "one class name with two texts (members 1, 2)",
        ),
    ],
    ids=[
        "two-texts",
        "two-places",
        "place-before-text",
        "smaller-first",
        "first-fault",
    ],
)
def test_joined_frames_are_refused_by_the_decision_for_one_class_twice(
    later: list[tuple[int, str, str, str]], name: str, path: str, reason: str
) -> None:
    parts = (
        _part(1, "a.py", "Zed", "1"),
        _part(1, "b.py", "Bee", "2"),
        *[_part(*item) for item in later],
    )

    refusal = _handler_module().join_same_path(parts)

    assert (refusal.method, refusal.parameter, refusal.reason) == (name, path, reason)
