# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Import names in a declared frame layout and join (OMN-28771)."""

from __future__ import annotations

import pytest

from tests.nodes.node_node_frame_compute.join_support import (
    ANSWERS,
    MODELS,
    join_declared,
    join_request,
    layout_request,
)
from tests.nodes.node_node_frame_compute.layout_support import (
    files_of,
    lay_out_declared,
)


@pytest.mark.unit
def test_one_name_per_line_keeps_all_three_names_in_order() -> None:
    request = join_request()
    # An aliased field adds Field to the usual BaseModel and ConfigDict imports.
    layout = request["members"][0]["layout"]
    layout["existing"] = [{"name": "CAP_KEY", "module": "omnimarket.keys"}]
    layout["aliases"] = [
        {"record": "ModelBedRule", "field": "cap", "constant": "CAP_KEY"}
    ]
    plain = join_declared(request)
    assert plain.refusals == ()
    expected = files_of(plain)
    line = "from pydantic import BaseModel, ConfigDict, Field\n"
    assert expected[MODELS].count(line) == 1
    request["one_name_per_line_imports"] = [{"path": MODELS, "module": "pydantic"}]

    written = join_declared(request)

    assert written.refusals == ()
    expected[MODELS] = expected[MODELS].replace(
        line, "from pydantic import (\n    BaseModel,\n    ConfigDict,\n    Field,\n)\n"
    )
    assert files_of(written) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    ("imports", "calls", "origin"),
    [
        (
            (
                "from itertools import chain as one",
                "from itertools import chain as two",
            ),
            "one(())\ntwo(())\n",
            "itertools.chain",
        ),
        # The protocol uses BaseModel, while only the body uses its alias.
        (
            ("from pydantic import BaseModel as Model",),
            "isinstance(plan, Model)\n",
            "pydantic.BaseModel",
        ),
    ],
)
def test_layout_and_join_of_one_refuse_a_used_import_under_two_names(
    imports: tuple[str, ...], calls: str, origin: str
) -> None:
    layout = layout_request(2, imports=imports, answer=calls + ANSWERS["apply_plan"])
    request = join_request()
    request["members"] = [{"operation": "bed_apply", "primary": True, "layout": layout}]

    single = lay_out_declared(layout)
    joined = join_declared(request)

    for result, suffix in ((single, ""), (joined, " (members 0, 0)")):
        assert result.files == ()
        assert result.handler_path == ""
        assert [(item.parameter, item.reason) for item in result.refusals] == [
            (origin, f"one import under two names{suffix}")
        ]
