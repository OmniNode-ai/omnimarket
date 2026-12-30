# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A join that has no one right answer ends in one refusal and no file (OMN-28784).

Every refusal names the place in ``parameter`` and ends its reason with the members, counted from 0.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from tests.nodes.node_node_frame_compute.join_support import (
    ENUMS,
    MODELS,
    MODELS_MODULE,
    classes_of,
    join_declared,
    join_request,
    layout_request,
    member,
)

_EXTRA = "src/omnimarket/models/model_bed_toy_extra.py"


def _refused(request: dict[str, Any], parameter: str, reason: str) -> None:
    result = join_declared(request)

    assert result.files == ()
    assert result.handler_path == ""
    assert [(item.parameter, item.reason) for item in result.refusals] == [
        (parameter, reason)
    ]


def _replaced(*layouts: tuple[int, dict[str, Any]]) -> dict[str, Any]:
    """The watering join with the layout of some members replaced."""
    request = join_request()
    for index, layout in layouts:
        request["members"][index]["layout"] = layout
    return request


def _also(index: int, *lines: str) -> dict[str, Any]:
    """The layout of one member whose answer first runs ``lines``."""
    imports: list[str] = [
        line for line in lines if line.startswith(("from ", "import "))
    ]
    statements = "".join(
        f"{line}\n" for line in lines if not line.startswith(("from ", "import "))
    )
    base = layout_request(index)
    own = [
        line
        for line in base["frame"]["protocol_source"].splitlines()
        if line.startswith(("import itertools", "from typing import cast"))
    ]
    answer = base["frame"]["bodies"][0]["source"].split('"""\n', 1)[1]
    return layout_request(
        index,
        imports=[*own, *imports],
        answer=statements + "".join(f"{line[4:]}\n" for line in answer.splitlines()),
    )


def test_joined_frames_are_refused_for_an_empty_list() -> None:
    request = join_request()
    request["members"] = []

    _refused(request, "members", "an empty member list")


def test_joined_frames_are_refused_without_a_primary() -> None:
    request = join_request()
    for item in request["members"]:
        item["primary"] = False

    _refused(request, "members", "no primary member")


def test_joined_frames_are_refused_with_two_primaries() -> None:
    request = join_request()
    request["members"][3]["primary"] = True

    _refused(request, "primary", "two primary members (members 1, 3)")


@pytest.mark.parametrize(
    ("key", "value", "reason"),
    [
        (
            "package_root",
            "omnimarket.other_nodes",
            "another package root than the node's (member 2)",
        ),
        ("node_kind", "reducer", "another node kind than the node's (member 2)"),
    ],
    ids=["package-root", "node-kind"],
)
def test_joined_frames_are_refused_for_a_member_of_another_node(
    key: str, value: str, reason: str
) -> None:
    request = join_request()
    request["members"][2]["layout"]["frame"][key] = value

    _refused(request, key, reason)


def test_joined_frames_are_refused_for_one_operation_twice() -> None:
    request = join_request()
    request["members"][2]["operation"] = "bed_plan"

    _refused(request, "bed_plan", "one operation twice (members 0, 2)")


def test_joined_frames_are_refused_for_member_document_facts() -> None:
    request = join_request()
    documents = dict(request["documents"])
    contract = {**documents["contract"], "operation": "bed_report_other"}
    del documents["timeout_ms"], documents["ticket"]
    del documents["metadata_header"], documents["key_orders"]
    del contract["contract_name"], contract["node_name"], contract["runtime_profiles"]
    request["members"][3]["layout"]["documents"] = {**documents, "contract": contract}

    _refused(
        request,
        "documents",
        "the node's document facts stand at the join only (member 3)",
    )


def test_joined_frames_are_refused_for_a_join_level_operation() -> None:
    request = join_request()
    request["documents"]["contract"]["operation"] = "bed_plan"

    with pytest.raises(ValueError, match="operation"):
        join_declared(request)


def test_joined_frames_are_refused_for_a_refused_member_with_its_place() -> None:
    request = join_request()
    request["members"][2]["layout"]["body_digests"][0]["sha256"] = "0" * 64

    result = join_declared(request)

    assert result.files == ()
    assert [(item.method, item.reason) for item in result.refusals] == [
        ("apply_plan", "body digest mismatch (member 2)")
    ]


def test_joined_frames_are_refused_for_a_member_its_frame_refuses() -> None:
    unknown = layout_request(2, parameters="plan: ModelBedPlan, tank_litres: Tank")

    result = join_declared(_replaced((2, unknown)))

    assert result.files == ()
    (refusal,) = result.refusals
    assert (refusal.method, refusal.parameter) == ("apply_plan", "tank_litres")
    assert refusal.reason.endswith(" (member 2)")


def test_joined_frames_are_refused_for_one_handler_file_twice() -> None:
    request = join_request()
    again = member(0)
    again["operation"], again["primary"] = "bed_plan_again", False
    request["members"].append(again)

    _refused(
        request,
        "handler_bed_plan_compute.py",
        "one handler file twice (members 0, 4)",
    )


def test_joined_frames_are_refused_for_one_path_in_two_file_roles() -> None:
    moved = layout_request(2, protocol_path=ENUMS)
    moved["types_files"] = [
        {**item, "path": _EXTRA} if item["path"] == ENUMS else item
        for item in moved["types_files"]
    ]

    _refused(_replaced((2, moved)), ENUMS, "one path in two file roles (members 0, 2)")


def _no_docstring(request: dict[str, Any]) -> None:
    del request["docstrings"][0]


def _two_docstrings(request: dict[str, Any]) -> None:
    request["docstrings"].append({"path": ENUMS, "docstring": "Again."})


def _stray_docstring(request: dict[str, Any]) -> None:
    request["docstrings"].append({"path": _EXTRA, "docstring": "Nothing."})


@pytest.mark.parametrize(
    ("change", "parameter", "reason"),
    [
        (
            _no_docstring,
            ENUMS,
            "a joined file without a docstring (members 0, 1, 2, 3)",
        ),
        (_two_docstrings, ENUMS, "two docstrings for one file"),
        (_stray_docstring, _EXTRA, "a docstring for a file no member writes"),
    ],
    ids=["missing", "double", "unwritten"],
)
def test_joined_frames_are_refused_for_the_docstrings(
    change: Callable[[dict[str, Any]], None], parameter: str, reason: str
) -> None:
    request = join_request()
    change(request)

    _refused(request, parameter, reason)


def test_joined_frames_are_refused_for_one_name_with_two_imports() -> None:
    other = _also(3, "from typing_extensions import cast", 'cast(str, "x")')

    _refused(_replaced((3, other)), "cast", "one name for two imports (members 1, 3)")


def test_joined_frames_are_refused_for_two_symbols_under_one_alias() -> None:
    first = _also(0, "from itertools import chain as pick", "pick(())")
    second = _also(2, "from itertools import repeat as pick", "pick(1, 0)")

    _refused(
        _replaced((0, first), (2, second)),
        "pick",
        "one name for two imports (members 0, 2)",
    )


def test_joined_frames_are_refused_for_two_aliases_of_one_member() -> None:
    both = _also(
        2,
        "from itertools import chain as one",
        "from itertools import chain as two",
        "one(())",
        "two(())",
    )

    _refused(
        _replaced((2, both)),
        "itertools.chain",
        "one import under two names (members 2, 2)",
    )


def test_joined_frames_are_refused_for_an_alias_beside_the_plain_name() -> None:
    aliased = _also(2, "from typing import cast as recast", 'recast(str, "x")')

    _refused(
        _replaced((2, aliased)),
        "typing.cast",
        "one import under two names (members 1, 2)",
    )


def test_joined_frames_are_refused_for_an_import_of_a_name_another_defines() -> None:
    shadow = _also(
        2, "from fractions import Fraction as ModelBedNote", "ModelBedNote()"
    )

    _refused(
        _replaced((2, shadow)),
        "ModelBedNote",
        "a name one member imports and one defines (members 2, 3)",
    )


def test_joined_frames_are_refused_for_an_import_of_a_written_file() -> None:
    reaching = _also(2, f"from {MODELS_MODULE} import ModelBedRule", "ModelBedRule")

    _refused(
        _replaced((2, reaching)),
        "ModelBedRule",
        "an import of a file the join writes (member 2)",
    )


def test_joined_frames_are_refused_for_one_class_name_with_two_texts() -> None:
    other = [
        (text.replace('"bean"', '"pea"'), name) if name == "EnumCrop" else (text, name)
        for text, name in classes_of(1)
    ]
    result = join_declared(_replaced((1, layout_request(1, classes=other))))

    assert result.files == ()
    assert [(i.method, i.parameter, i.reason) for i in result.refusals] == [
        ("EnumCrop", ENUMS, "one class name with two texts (members 0, 1)")
    ]


def test_joined_frames_are_refused_for_one_class_at_two_places() -> None:
    moved = layout_request(2)
    moved["types_files"] = [
        {**item, "path": _EXTRA} if item["path"] == ENUMS else item
        for item in moved["types_files"]
    ]
    request = _replaced((2, moved))
    request["docstrings"].append({"path": _EXTRA, "docstring": "Elsewhere."})

    result = join_declared(request)

    assert result.files == ()
    assert [(i.method, i.parameter, i.reason) for i in result.refusals] == [
        (
            "EnumWaterReason",
            _EXTRA,
            f"one class at two places: {ENUMS} and {_EXTRA} (members 0, 2)",
        )
    ]


def test_joined_frames_are_refused_for_a_handler_class_that_is_a_shared_class() -> None:
    clash = [*classes_of(2)]
    clash.append(("class HandlerBedPlanCompute(BaseModel):\n    x: int\n", "ModelX"))
    layout = layout_request(
        2,
        classes=clash,
        files={
            ENUMS: ["EnumWaterReason"],
            MODELS: [
                "ModelBedPlan",
                "HandlerBedPlanCompute",
                "ModelBedApplyComputeRequest",
                "ModelBedApplyComputeResult",
            ],
        },
    )

    _refused(
        _replaced((2, layout)),
        "HandlerBedPlanCompute",
        "one class at two places (members 0, 2)",
    )
