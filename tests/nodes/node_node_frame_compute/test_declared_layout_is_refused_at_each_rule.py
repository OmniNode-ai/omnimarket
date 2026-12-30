# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Each rule of a declared layout is refused on its own, with no other rule to catch it (OMN-28771)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from tests.nodes.node_node_frame_compute.layout_support import kept_request, lay_out

_TYPES = "src/omnimarket/models/model_projection_request_noop.py"
_PROTOCOL = "ProtocolProjectionRequestNoop"
_FACTS = "ModelRequestNoopFacts"
_STAGE = "EnumRequestNoopStage"
_HEADER = "documents.header"

Change = Callable[[dict[str, Any]], object]


def _types_docstring(text: str) -> Change:
    return lambda r: r["types_files"][0].update(docstring=text)


def _constant(name: str) -> Change:
    def change(request: dict[str, Any]) -> None:
        request["aliases"][0]["constant"] = name
        request["existing"][1]["name"] = name

    return change


def _record_as_constant(request: dict[str, Any]) -> None:
    _constant(_FACTS)(request)
    request["types_files"][0]["names"].remove(_FACTS)


def _header(line: str) -> Change:
    return lambda r: r["documents"]["header"].append(line)


def _second_protocol(request: dict[str, Any]) -> None:
    first = request["protocol_files"][0]
    request["protocol_files"].append(
        {**first, "path": "src/omnimarket/protocols/protocol_other.py"}
    )


# label -> (what is wrong, the name the refusal carries)
_WRONG: dict[str, tuple[Change, str]] = {
    "blank docstring": (_types_docstring("  "), _TYPES),
    "three double quotes inside": (_types_docstring('a """ b'), _TYPES),
    "a backslash": (_types_docstring("a\\b"), _TYPES),
    "a trailing double quote": (_types_docstring('the "word"'), _TYPES),
    "a NUL character in a docstring": (_types_docstring("a\x00b"), _TYPES),
    "a header line holding a second line": (_header("a\nname: other"), _HEADER),
    "a header line holding a NUL character": (_header("a\x00b"), _HEADER),
    "a keyword as existing name": (_constant("class"), "class"),
    "a place without the py ending": (
        lambda r: r["types_files"][0].update(path="src/omnimarket/models/modelxyz"),
        "src/omnimarket/models/modelxyz",
    ),
    "a record that is only existing": (_record_as_constant, _FACTS),
    "an alias of an enum": (
        lambda r: r["aliases"][0].update(record=_STAGE, field="CALL"),
        _STAGE,
    ),
    "two protocols of one name": (_second_protocol, _PROTOCOL),
    "a protocol named like an existing name": (
        lambda r: r["protocol_files"][0].update(name="NOOP_REASON_KEY"),
        "NOOP_REASON_KEY",
    ),
}


@pytest.mark.parametrize("label", list(_WRONG))
def test_declared_layout_is_refused_at_each_rule(label: str) -> None:
    change, offender = _WRONG[label]
    request = kept_request()
    change(request)

    result = lay_out(request)

    assert result.files == ()
    assert result.refusals, label
    refusal = result.refusals[0]
    assert offender in {refusal.method, refusal.parameter}, refusal
