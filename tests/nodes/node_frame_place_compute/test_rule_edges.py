# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Edges of the written rules that the placement and refusal cases do not reach (OMN-28743)."""

from __future__ import annotations

import importlib

import pytest

from .cases import OPEN, body, case, text
from .support import HANDLER, call, request_of

pytestmark = pytest.mark.unit

_GOOD = "def decide(value: int) -> int:\n    return value * 2\n"


def test_statement_on_the_closing_line_of_a_long_header_is_not_open() -> None:
    present = text(
        "def decide(",
        "    value: int,",
        ") -> int: raise NotImplementedError",
    )
    item = case("a", {"src/pkg/handler.py": present}, [body()], {"a": _GOOD})
    result = call(request_of(item))
    assert result.refusal is not None
    assert result.refusal.reason.value == "target_not_open"


def test_answer_body_on_the_closing_line_of_a_long_header_is_refused() -> None:
    answer = text("def decide(", "    value: int,", ") -> int: return value")
    item = case("a", {"src/pkg/handler.py": OPEN}, [body()], {"a": answer})
    result = call(request_of(item))
    assert result.refusal is not None
    assert result.refusal.reason.value == "answer_not_one_function"


def test_alias_line_after_a_last_line_without_line_ending() -> None:
    handler = importlib.import_module(HANDLER)
    models = importlib.import_module(
        "omnimarket.nodes.node_frame_place_compute.models.model_frame_place_compute"
    )
    wanted = models.ModelPlaceImport(module="m", name="B", alias="C")
    merged = handler.import_line_merged("from m import A", (wanted,))
    assert merged.splitlines() == ["from m import A", "from m import B as C"]


@pytest.mark.parametrize(
    "source",
    [
        "def a() -> None:\n    __x__ = 1\n\n\ndef b() -> int:\n    return __x__\n",
        "class A:\n    x = __x__\n",
        "f = lambda: __x__\n",
    ],
    ids=["stored_in_another_function", "class_body", "lambda"],
)
def test_double_underscore_name_read_without_a_binding_is_refused(source: str) -> None:
    refusal = importlib.import_module(HANDLER).module_refusal("src/pkg/a.py", source)
    assert refusal is not None
    assert (refusal.reason.value, refusal.name) == ("unresolved_name", "__x__")


def test_double_underscore_name_a_function_binds_itself_is_accepted() -> None:
    source = "def a() -> int:\n    __x__ = 1\n    return __x__\n"
    assert (
        importlib.import_module(HANDLER).module_refusal("src/pkg/a.py", source) is None
    )
