# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A protocol the frame cannot express is refused by method and parameter, with no output (OMN-28641 AC1)."""

from __future__ import annotations

import textwrap

import pytest

from omnimarket.models.model_code_job import EnumCodeNodeKind
from omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_compute import (
    HandlerNodeFrameCompute,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelNodeFrameComputeRequest,
    ModelNodeFrameComputeResult,
)

_HEAD = "from typing import Protocol\n"


def _frame(
    methods: str,
    *,
    before: str = "",
    kind: EnumCodeNodeKind = EnumCodeNodeKind.COMPUTE,
) -> ModelNodeFrameComputeResult:
    source = f"{_HEAD}{before}\n\nclass Rules(Protocol):\n{textwrap.indent(methods, '    ')}\n"
    return HandlerNodeFrameCompute().handle(
        ModelNodeFrameComputeRequest(
            node_name="Sample",
            node_kind=kind,
            protocol_name="Rules",
            protocol_source=source,
        )
    )


def _refused(
    result: ModelNodeFrameComputeResult, method: str, parameter: str, reason: str
) -> None:
    assert result.files == ()
    assert result.decisions == ()
    assert result.models_path == ""
    assert [(r.method, r.parameter, r.reason) for r in result.refusals] == [
        (method, parameter, reason)
    ]


@pytest.mark.unit
def test_refused_protocol_control_the_plain_method_is_written() -> None:
    result = _frame("def a(self, x: int) -> int: ...")
    assert result.refusals == ()
    assert len(result.files) == 5


@pytest.mark.unit
@pytest.mark.parametrize(
    ("methods", "method", "parameter", "reason"),
    [
        ("def a(self, x) -> int: ...", "a", "x", "no type"),
        ("def a(self, x: int): ...", "a", "return", "no type"),
        ("def a(self, *x: int) -> int: ...", "a", "*x", "*args"),
        ("def a(self, **x: int) -> int: ...", "a", "**x", "**kwargs"),
        ("@property\ndef a(self) -> int: ...", "a", "", "a property"),
        ("def a(self) -> Iterator[int]: ...", "a", "", "a generator"),
        ("async def a(self) -> AsyncIterator[int]: ...", "a", "", "an async generator"),
        ("async def a(self) -> int: ...", "a", "", "an async method"),
        (
            "def a(self, x: int = len([])) -> int: ...",
            "a",
            "x",
            "a default that is not a constant",
        ),
        (
            "def a(self, x: dict[str, int]) -> int: ...",
            "a",
            "x",
            "a type the tables do not know",
        ),
        (
            "def a(self, x: int) -> Unknown: ...",
            "a",
            "return",
            "a type the tables do not know",
        ),
        ("def a(self, f: Callable[[int], int]) -> int: ...", "a", "f", "a callback"),
        (
            "def a(self) -> int: ...\ndef a(self) -> str: ...",
            "a",
            "",
            "two methods with one name",
        ),
        (
            "def a(self, x: int, /) -> int: ...",
            "a",
            "self",
            "a positional-only parameter",
        ),
        ("def a(self, request: int) -> int: ...", "a", "request", "a reserved name"),
        ("def handle(self) -> int: ...", "handle", "", "a reserved name"),
        ("x: int", "x", "", "a protocol holds only methods"),
        (
            "def a_value(self) -> int: ...",
            "a_value",
            "",
            "a name ending in _value belongs to the handler",
        ),
        (
            "def a(self) -> int:\n    r'\\d'",
            "a",
            "",
            "a docstring the frame cannot carry",
        ),
        ("def a(self, datetime: int) -> int: ...", "a", "datetime", "a reserved name"),
        (
            "def a(self, b: int) -> int: ...\ndef b(self) -> int: ...",
            "a",
            "b",
            "names a decision that has not run yet",
        ),
    ],
    ids=[
        "no_type_parameter",
        "no_type_return",
        "star_args",
        "star_kwargs",
        "property",
        "generator",
        "async_generator",
        "async_method",
        "default_not_constant",
        "unknown_parameter_type",
        "unknown_return_type",
        "callback",
        "two_methods",
        "positional_only",
        "reserved_parameter",
        "reserved_method",
        "not_a_method",
        "value_suffix",
        "bad_docstring",
        "reserved_datetime",
        "not_yet_run",
    ],
)
def test_refused_protocol_names_method_and_parameter(
    methods: str, method: str, parameter: str, reason: str
) -> None:
    _refused(_frame(methods), method, parameter, reason)


@pytest.mark.unit
def test_refused_protocol_effect_is_not_built_yet() -> None:
    result = _frame("def a(self) -> int: ...", kind=EnumCodeNodeKind.EFFECT)
    _refused(result, "", "", "the kind effect is not built yet")


@pytest.mark.unit
def test_refused_protocol_reducer_with_the_wrong_shape() -> None:
    result = _frame(
        "def a(self, event: int, state: int) -> int: ...",
        kind=EnumCodeNodeKind.REDUCER,
    )
    _refused(result, "a", "event", "a reducer decision takes (state, event)")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("before", "method", "parameter", "reason"),
    [
        ("from .records import Row\n", "", "", "a relative import"),
        ("from os import path\n", "", "", "an import the frame does not carry"),
        ("helper = 1\n", "", "", "only imports, records, enums and one protocol"),
        ("class Row:\n    a: dict\n", "Row", "a", "a type the tables do not know"),
        (
            "class ModelSampleRequest:\n    a: int\n",
            "ModelSampleRequest",
            "",
            "a reserved name",
        ),
    ],
)
def test_refused_protocol_names_what_stands_beside_it(
    before: str, method: str, parameter: str, reason: str
) -> None:
    result = _frame("def a(self) -> int: ...", before=before)
    _refused(result, method, parameter, reason)


@pytest.mark.unit
def test_refused_protocol_a_parameter_named_like_a_record() -> None:
    result = _frame(
        "def a(self, Row: int) -> int: ...", before="class Row:\n    a: int\n"
    )
    _refused(result, "a", "Row", "a reserved name")
