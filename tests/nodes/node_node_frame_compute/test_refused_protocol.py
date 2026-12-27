# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A protocol the frame cannot express is refused by method and parameter, with no output (OMN-28641 AC1)."""

from __future__ import annotations

import ast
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


@pytest.mark.unit
def test_frame_from_protocol_keyword_only_parameter_is_written() -> None:
    result = _frame("def a(self, *, x: int) -> int: ...")
    assert result.refusals == ()
    assert result.decisions[0].signature == "def a(\n    *,\n    x: int,\n) -> int:"


@pytest.mark.unit
def test_refused_protocol_non_constant_default_is_refused() -> None:
    result = _frame("def a(self, *, x: int = len([])) -> int: ...")
    _refused(result, "a", "x", "a default that is not a constant")


@pytest.mark.unit
def test_refused_protocol_non_constant_default_in_before_class_is_refused() -> None:
    result = _frame(
        "def a(self) -> int: ...",
        before="class Row:\n    a: int = len([])\n",
    )
    _refused(result, "Row", "a", "a default that is not a constant")


@pytest.mark.unit
def test_frame_from_protocol_negative_constant_default_is_written() -> None:
    result = _frame("def a(self, x: int = -3) -> int: ...")
    assert result.refusals == ()
    models_file = next(f for f in result.files if f.relative_path == result.models_path)
    assert "    x: int = -3" in models_file.content.splitlines()


@pytest.mark.unit
def test_refused_protocol_method_without_self_is_refused() -> None:
    result = _frame("def a(x: int) -> int: ...")
    _refused(result, "a", "self", "a method takes self first")


@pytest.mark.unit
def test_refused_protocol_second_protocol_is_refused() -> None:
    result = _frame(
        "def a(self) -> int: ...",
        before="class Other(Protocol):\n    def b(self) -> int: ...\n",
    )
    _refused(result, "Other", "", "one protocol per node")


@pytest.mark.unit
def test_refused_protocol_docstring_only_is_refused() -> None:
    result = _frame('"""Nothing."""')
    _refused(result, "Rules", "", "a protocol with no method")


@pytest.mark.unit
def test_refused_protocol_docstring_ending_in_double_quote_is_refused() -> None:
    result = _frame("def a(self) -> int:\n    'say \"x\"'")
    _refused(result, "a", "", "a docstring the frame cannot carry")


@pytest.mark.unit
def test_refused_protocol_duplicate_request_field_with_two_types_is_refused() -> None:
    result = _frame("def a(self, x: int) -> int: ...\ndef b(self, x: str) -> int: ...")
    _refused(result, "b", "x", "one request field with two types or defaults")


@pytest.mark.unit
def test_refused_protocol_parameter_taking_result_of_wrong_type_is_refused() -> None:
    result = _frame("def a(self) -> int: ...\ndef b(self, a: str) -> int: ...")
    _refused(result, "b", "a", "takes the result of 'a', which is int")


@pytest.mark.unit
def test_refused_protocol_default_on_result_parameter_is_refused() -> None:
    result = _frame("def a(self) -> int: ...\ndef b(self, a: int = 1) -> int: ...")
    _refused(result, "b", "a", "a default on a parameter that takes a result")


@pytest.mark.unit
def test_refused_protocol_reducer_return_without_state_field_is_refused() -> None:
    result = _frame(
        "def a(self, state: S, event: int) -> Out: ...",
        before="class S:\n    n: int\nclass Out:\n    other: int\n",
        kind=EnumCodeNodeKind.REDUCER,
    )
    _refused(
        result,
        "a",
        "return",
        "returns one record with a field 'state' of the state's type",
    )


@pytest.mark.unit
def test_refused_protocol_reducer_with_two_decisions_is_refused() -> None:
    result = _frame(
        "def a(self, state: S, event: int) -> Out: ...\ndef b(self) -> int: ...",
        before="class S:\n    n: int\nclass Out:\n    state: S\n",
        kind=EnumCodeNodeKind.REDUCER,
    )
    _refused(result, "b", "", "a reducer has one decision")


@pytest.mark.unit
def test_refused_protocol_reducer_decision_with_defaults_is_refused() -> None:
    result = _frame(
        "def a(self, state: S | None = None, event: int = 1) -> Out: ...",
        before="class S:\n    n: int\nclass Out:\n    state: S | None\n",
        kind=EnumCodeNodeKind.REDUCER,
    )
    _refused(result, "a", "state", "a reducer decision takes (state, event)")


@pytest.mark.unit
def test_refused_protocol_duplicate_class_name_is_refused() -> None:
    result = _frame(
        "def a(self) -> int: ...",
        before="class Row:\n    a: int\nclass Row:\n    b: int\n",
    )
    _refused(result, "Row", "", "a reserved name")


def _models_text(result: ModelNodeFrameComputeResult) -> str:
    assert result.refusals == ()
    return next(
        f.content for f in result.files if f.relative_path == result.models_path
    )


@pytest.mark.unit
def test_frame_from_protocol_emoji_default_is_written() -> None:
    result = _frame(r'def a(self, flag: str = "\U0001F525") -> int: ...')
    text = _models_text(result)
    flag_lines = [line for line in text.splitlines() if line.startswith("    flag: ")]
    assert len(flag_lines) == 1
    assert ast.literal_eval(flag_lines[0].split("=", 1)[1].strip()) == "\U0001f525"


@pytest.mark.unit
def test_frame_from_protocol_str_enum_member_is_written() -> None:
    result = _frame(
        "def a(self, x: E) -> int: ...",
        before='from enum import StrEnum\nclass E(StrEnum):\n    HOT = "\\U0001F525"\n',
    )
    text = _models_text(result)
    hot_lines = [line for line in text.splitlines() if line.startswith("    HOT = ")]
    assert len(hot_lines) == 1
    assert ast.literal_eval(hot_lines[0].split("=", 1)[1].strip()) == "\U0001f525"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("import_line", "methods", "method", "parameter", "reason"),
    [
        (
            "from collections.abc import Callable\n",
            "def a(self, f: Callable[[int], int]) -> int: ...",
            "a",
            "f",
            "a callback",
        ),
        (
            "from collections.abc import AsyncIterator\n",
            "def a(self) -> AsyncIterator[int]: ...",
            "a",
            "",
            "an async generator",
        ),
        (
            "from collections.abc import Iterator\n",
            "def a(self) -> Iterator[int]: ...",
            "a",
            "",
            "a generator",
        ),
        (
            "from collections.abc import Sequence\n",
            "def a(self, s: Sequence[int]) -> int: ...",
            "a",
            "s",
            "an import the frame does not carry",
        ),
        (
            "from uuid import UUID\n",
            "def a(self, u: UUID) -> int: ...",
            "a",
            "u",
            "an import the frame does not carry",
        ),
        (
            "from pathlib import Path\n",
            "def a(self) -> Path: ...",
            "a",
            "return",
            "an import the frame does not carry",
        ),
        (
            "from datetime import date as datetime\n",
            "def a(self, d: datetime) -> int: ...",
            "a",
            "d",
            "an import the frame does not carry",
        ),
        (
            "from typing import Any as str\n",
            "def a(self, d: str) -> int: ...",
            "a",
            "d",
            "an import the frame does not carry",
        ),
        (
            "from .records import Row\n",
            "def a(self, r: Row) -> int: ...",
            "a",
            "r",
            "a relative import",
        ),
    ],
)
def test_refused_protocol_unsupported_import(
    import_line: str, methods: str, method: str, parameter: str, reason: str
) -> None:
    result = _frame(methods, before=import_line)
    _refused(result, method, parameter, reason)


@pytest.mark.unit
def test_frame_from_protocol_unused_imports_are_not_refused() -> None:
    result = _frame(
        "def a(self) -> int: ...",
        before="from uuid import UUID\nfrom os import path\nfrom .records import Row\n",
    )
    assert result.refusals == ()
    assert len(result.files) == 5


@pytest.mark.unit
@pytest.mark.parametrize(
    ("before", "methods", "method", "parameter"),
    [
        ("", "def a(self, x: float = 1e999) -> int: ...", "a", "x"),
        ("", "def a(self, x: float = -1e999) -> int: ...", "a", "x"),
        ("class Row:\n    a: float = 1e999\n", "def a(self) -> int: ...", "Row", "a"),
    ],
)
def test_refused_protocol_non_finite_default(
    before: str, methods: str, method: str, parameter: str
) -> None:
    result = _frame(methods, before=before)
    _refused(result, method, parameter, "a default that is not a finite number")


@pytest.mark.unit
def test_refused_protocol_extra_base_is_refused() -> None:
    source = (
        "from typing import Protocol, SupportsInt\n\n"
        "class Rules(SupportsInt, Protocol):\n"
        "    def a(self) -> int: ...\n"
    )
    result = HandlerNodeFrameCompute().handle(
        ModelNodeFrameComputeRequest(
            node_name="Sample",
            node_kind=EnumCodeNodeKind.COMPUTE,
            protocol_name="Rules",
            protocol_source=source,
        )
    )
    _refused(result, "Rules", "", "a protocol has no further base")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("before", "methods", "method", "parameter", "reason"),
    [
        (
            "",
            "def a(self, x: str = '\\ud800') -> int: ...",
            "a",
            "x",
            "a default text with a lone surrogate",
        ),
        (
            "from enum import StrEnum\nclass E(StrEnum):\n    A = '\\udfff'\n",
            "def a(self, x: E) -> int: ...",
            "E",
            "",
            "an enum is a StrEnum of text values",
        ),
        (
            "from os import path as BaseModel\nclass Row(BaseModel):\n    n: int\n",
            "def a(self) -> int: ...",
            "Row",
            "",
            "an import the frame does not carry",
        ),
        (
            "from mylib import StrEnum\nclass E(StrEnum):\n    A = 'a'\n",
            "def a(self) -> int: ...",
            "E",
            "",
            "an import the frame does not carry",
        ),
        (
            "from typing_extensions import Protocol\n",
            "def a(self) -> int: ...",
            "Rules",
            "",
            "an import the frame does not carry",
        ),
        (
            "from uuid import UUID\nclass Row:\n    a: UUID\n",
            "def a(self) -> int: ...",
            "Row",
            "a",
            "an import the frame does not carry",
        ),
        (
            "from .records import Row\nfrom uuid import UUID\n",
            "def a(self, x: dict[Row, UUID]) -> int: ...",
            "a",
            "x",
            "a relative import",
        ),
        (
            "from os import *\n",
            "def a(self) -> int: ...",
            "",
            "",
            "an import the frame does not carry",
        ),
    ],
)
def test_refused_protocol_names_the_place_that_uses_the_import_or_text(
    before: str, methods: str, method: str, parameter: str, reason: str
) -> None:
    result = _frame(methods, before=before)
    _refused(result, method, parameter, reason)


@pytest.mark.unit
def test_refused_protocol_the_protocol_declared_twice_is_refused() -> None:
    result = _frame(
        "def a(self) -> int: ...",
        before="class Rules(Protocol):\n    def b(self) -> int: ...\n",
    )
    _refused(result, "Rules", "", "one protocol per node")
