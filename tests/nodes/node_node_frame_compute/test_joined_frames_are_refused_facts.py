# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A join request that leaves a fact out, or names what is not there, gives no file (OMN-28784)."""

from __future__ import annotations

import re
from typing import Any

import pytest

from tests.nodes.node_node_frame_compute.join_support import (
    METHODS,
    PROTOCOLS,
    ROOT,
    join_declared,
    join_request,
    layout_request,
    redigest,
)

_LEFT_OUT = (
    ("bare_protocol_classes",),
    ("decisions_with_protocol_docstring",),
    ("one_name_per_line_imports",),
    ("documents",),
    *(
        ("documents", key)
        for key in ("metadata_header", "timeout_ms", "ticket", "key_orders")
    ),
    *(
        ("documents", "contract", key)
        for key in ("contract_name", "node_name", "runtime_profiles", "replay")
    ),
    ("documents", "contract", "descriptor", "runtime_profiles"),
    *(
        ("documents", "contract", "runtime_dispatch", key)
        for key in (
            "addressable",
            "invocation_mode",
            "reason",
            "external_trigger",
            "on_demand",
        )
    ),
    *(
        ("documents", "contract", "metadata", key)
        for key in (
            "description",
            "author",
            "license",
            "created",
            "transport_type",
            "tags",
        )
    ),
    ("documents", "metadata", "omnibase_core_compat"),
)


@pytest.mark.parametrize("path", _LEFT_OUT, ids=[".".join(p) for p in _LEFT_OUT])
def test_joined_frames_are_refused_with_a_field_left_out(
    path: tuple[str, ...],
) -> None:
    request = join_request()
    holder: dict[str, Any] = request
    for key in path[:-1]:
        holder = holder[key]
    del holder[path[-1]]

    with pytest.raises(ValueError, match=path[-1]):
        join_declared(request)


@pytest.mark.parametrize(
    "path",
    [
        ("documents", "contract", "lifecycle"),
        ("documents", "contract", "descriptor"),
        ("documents", "metadata", "version"),
        ("bare_protocol_classes",),
    ],
    ids=".".join,
)
def test_joined_frames_are_refused_with_null_where_a_value_is_required(
    path: tuple[str, ...],
) -> None:
    request = join_request()
    holder: dict[str, Any] = request
    for key in path[:-1]:
        holder = holder[key]
    holder[path[-1]] = None

    with pytest.raises(ValueError, match=path[-1]):
        join_declared(request)


def _refused(request: dict[str, Any], parameter: str, reason: str) -> None:
    result = join_declared(request)

    assert result.files == ()
    assert [(item.parameter, item.reason) for item in result.refusals] == [
        (parameter, reason)
    ]


@pytest.mark.parametrize(
    ("names", "parameter", "reason"),
    [
        (["ProtocolNobody"], "ProtocolNobody", "no protocol class of this name"),
        (["ModelBedPlan"], "ModelBedPlan", "no protocol class of this name"),
        (
            ["ProtocolBedPlanner", "ProtocolBedPlanner"],
            "ProtocolBedPlanner",
            "a bare protocol class named twice",
        ),
    ],
    ids=["unknown", "record", "twice"],
)
def test_joined_frames_are_refused_for_a_bare_class_that_is_not_one(
    names: list[str], parameter: str, reason: str
) -> None:
    request = join_request()
    request["bare_protocol_classes"] = names

    _refused(request, parameter, reason)


@pytest.mark.parametrize(
    ("operations", "parameter", "reason"),
    [
        (["bed_nobody"], "bed_nobody", "no member has this operation"),
        (
            ["bed_plan", "bed_plan"],
            "bed_plan",
            "an operation named twice for its docstring",
        ),
        (["bed_plan"], "bed_plan", "every decision has a docstring already (member 0)"),
    ],
    ids=["unknown", "twice", "has-one"],
)
def test_joined_frames_are_refused_for_a_docstring_that_cannot_be_written(
    operations: list[str], parameter: str, reason: str
) -> None:
    request = join_request()
    request["decisions_with_protocol_docstring"] = operations

    _refused(request, parameter, reason)


def test_joined_frames_are_refused_for_a_rule_the_protocol_does_not_hold() -> None:
    request = join_request()
    layout = request["members"][0]["layout"]
    frame, method = layout["frame"], METHODS[0]
    for holder, key in ((frame, "protocol_source"), (frame["bodies"][0], "source")):
        holder[key] = re.sub(f'\n +"""Answer {method}."""', "", holder[key])
    redigest(layout)
    request["decisions_with_protocol_docstring"] = ["bed_plan"]

    _refused(request, method, "the protocol method has no docstring (member 0)")


@pytest.mark.parametrize(
    ("path", "module"),
    [
        (f"{ROOT}/handlers/handler_nobody.py", "typing"),
        (PROTOCOLS, "nobody"),
    ],
    ids=["path", "module"],
)
def test_joined_frames_are_refused_for_an_import_that_is_not_written(
    path: str, module: str
) -> None:
    request = join_request()
    request["one_name_per_line_imports"] = [{"path": path, "module": module}]

    _refused(request, f"{path}: {module}", "no one-line import of this module")


def test_joined_frames_are_refused_for_one_import_named_twice() -> None:
    request = join_request()
    entry = {"path": PROTOCOLS, "module": "typing"}
    request["one_name_per_line_imports"] = [entry, entry]

    _refused(request, f"{PROTOCOLS}: typing", "no one-line import of this module")


@pytest.mark.parametrize(
    ("orders", "parameter", "reason"),
    [
        (
            [("contract.yaml", "", ["name"])],
            "contract.yaml",
            "a key order that is not exactly the written keys",
        ),
        (
            [("contract.yaml", "nowhere", ["name"])],
            "contract.yaml: nowhere",
            "a key order for a place that holds no mapping",
        ),
        (
            [("metadata.yaml", "name", ["a"])],
            "metadata.yaml: name",
            "a key order for a place that holds no mapping",
        ),
        (
            [
                ("contract.yaml", "replay", ["deterministic"]),
                ("contract.yaml", "replay", ["deterministic"]),
            ],
            "contract.yaml: replay",
            "two key orders for one place",
        ),
        (
            [("contract.yaml", "replay", ["deterministic", "deterministic"])],
            "contract.yaml: replay",
            "a key order that is not exactly the written keys",
        ),
    ],
    ids=["missing", "nowhere", "not-a-mapping", "twice", "key-twice"],
)
def test_joined_frames_are_refused_for_a_key_order_that_does_not_fit(
    orders: list[tuple[str, str, list[str]]], parameter: str, reason: str
) -> None:
    request = join_request()
    request["documents"]["key_orders"] = [
        {"document": document, "path": path, "keys": keys}
        for document, path, keys in orders
    ]

    _refused(request, parameter, reason)


@pytest.mark.parametrize("key", ["header", "metadata_header"])
def test_joined_frames_are_refused_for_a_header_of_two_lines(key: str) -> None:
    request = join_request()
    request["documents"][key] = ["one\ntwo: injected"]

    _refused(request, f"documents.{key}", "a header line must be one printable line")


def test_joined_frames_are_refused_for_a_decision_written_on_one_line() -> None:
    request = join_request()
    layout = request["members"][2]["layout"]
    layout["frame"]["bodies"][0]["source"] = (
        "def apply_plan(plan: ModelBedPlan, tank_litres: int) -> ModelBedPlan: "
        "return ModelBedPlan(litres=min(plan.litres, tank_litres), reason=plan.reason)"
    )
    redigest(layout)
    request["decisions_with_protocol_docstring"] = ["bed_apply"]

    _refused(request, "apply_plan", "a decision written on one line (member 2)")


def test_joined_frames_are_refused_for_two_one_line_imports_of_one_module() -> None:
    handler = f"{ROOT}/handlers/handler_bed_admit_compute.py"
    both = layout_request(
        1,
        imports=[
            "from typing import cast",
            "from itertools import chain as joined",
            "from itertools import repeat as again",
        ],
        answer=(
            "taken = set(joined(open_beds))\n"
            "spare = tuple(again(open_beds[0], 1))\n"
            "name = cast(str, reading.bed)\n"
            "if name in taken or spare:\n"
            "    return ModelBedAdmission(admitted=False, reason=EnumWaterReason.BUSY)\n"
            "return ModelBedAdmission(admitted=True, reason=EnumWaterReason.DRY)\n"
        ),
    )
    request = join_request()
    request["members"][1]["layout"] = both
    request["one_name_per_line_imports"] = [{"path": handler, "module": "itertools"}]

    _refused(request, f"{handler}: itertools", "no one-line import of this module")
