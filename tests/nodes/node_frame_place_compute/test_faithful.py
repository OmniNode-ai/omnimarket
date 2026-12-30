# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The placement never changes a meaning in silence (OMN-28743).

The finished file is compared with the tree that the request and the answers describe,
line separators that a reader could count differently are turned away, a still open answer
is refused and a name the request binds is asked of the symbol table. Every expected
result was written by hand. ``-k refused`` selects what is turned away, ``-k placement``
what is accepted.
"""

from __future__ import annotations

import ast
import importlib
import symtable
import textwrap
from typing import Any

import pytest

from .cases import OPEN, H, S, body, case, imp, one, opened, shared, text
from .support import HANDLER, MODELS, call, request_data, request_of

pytestmark = pytest.mark.unit

_GOOD = "def decide(value: int) -> int:\n    return value * 2\n"
_SMALL = one("    raise NotImplementedError")
_NEW_OPEN = text("def fresh() -> int:", "    raise NotImplementedError")


def _refused(item: dict[str, Any], reason: str, clause: str | None = None) -> None:
    result = call(request_of(item))
    assert result.refusal is not None, result.files
    assert result.refusal.reason.value == reason
    assert result.files == ()
    assert result.ranges == ()
    assert result.digest == ""
    dumped = result.refusal.model_dump(mode="json")
    if clause is None:
        assert "clause" not in dumped
    else:
        assert dumped["clause"] == clause


def _accepted(item: dict[str, Any]) -> dict[str, str]:
    result = call(request_of(item))
    assert result.refusal is None, result.refusal
    return {f.relative_path: f.content for f in result.files}


def _body(present: str, answer: str, **more: Any) -> dict[str, Any]:
    return case("c", {H: present}, [body(**more)], {"a": answer})


def _with_imports(present: str, *wanted: dict[str, str]) -> dict[str, Any]:
    return _body(present, _GOOD, imports=wanted)


def _literals(source: str) -> list[object]:
    return [n.value for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Constant)]


def _present(*head: str) -> str:
    return text(*head, "", "") + _SMALL


# --- texts, literals and line separators ----------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        'def decide(value: int) -> int:\n    s = """a\n    \nb"""\n    return value\n',
        '```python\n    def decide(value: int) -> int:\n        s = """a\n    \nb"""\n        return value\n```\n',
        'def decide(value: int) -> int:\n    s = f"""a\n    \nb{\n        value\n    }"""\n    return value\n',
    ],
    ids=["whitespace_only_line", "indented_and_fenced", "f_string"],
)
def test_placement_keeps_every_byte_of_a_literal(answer: str) -> None:
    returned = _accepted(_body(_SMALL, answer))[H]
    assert "a\n    \nb" in "".join(str(v) for v in _literals(returned))


@pytest.mark.parametrize(
    "separator",
    ["\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"],
    ids=["cr", "vt", "ff", "fs", "gs", "rs", "nel", "ls", "ps"],
)
def test_refused_answer_with_another_line_separator(separator: str) -> None:
    answer = f'def decide(value: int) -> int:\n    s = "a{separator}b"\n    return 1\n'
    _refused(_body(_SMALL, answer), "lines_ambiguous")


@pytest.mark.parametrize(
    "present",
    [
        "X = 1\rY = 2\n\n\n" + _SMALL,
        _SMALL + "\r",
        _SMALL.replace("\n", "\r\n") + "# note\r",
        "# a\u2028b\n" + _SMALL,
        "# coding: latin-1\n" + _SMALL,
        "\ufeff" + _SMALL,
    ],
    ids=["lone_cr", "trailing_cr", "mixed_endings", "ls", "latin_1", "byte_order_mark"],
)
def test_refused_present_file_with_ambiguous_lines(present: str) -> None:
    answer = 'def decide(value: int) -> int:\n    return len("é")\n'
    _refused(_body(present, answer), "lines_ambiguous")


def test_refused_definition_source_with_another_line_separator() -> None:
    source = 'def fresh() -> str:\n    """a\u2028b"""\n    raise NotImplementedError\n'
    item = case(
        "c", {H: "class Z:\n    pass\n"}, [opened(source, "fresh", before_class="Z")]
    )
    _refused(item, "lines_ambiguous")


def test_placement_utf_8_coding_line_is_accepted() -> None:
    present = "# coding: utf-8\n" + _SMALL
    answer = 'def decide(value: int) -> int:\n    return len("é")\n'
    assert _accepted(_body(present, answer))[H].startswith("# coding: utf-8\n")


# --- the finished tree against the expected tree --------------------------------


def test_refused_code_on_the_docstring_line_that_would_be_lost() -> None:
    answer = (
        'def decide(value: int) -> int:\n    """d"""; value += 1\n    return value\n'
    )
    _refused(_body(_SMALL, answer), "placement_not_faithful", "expected_tree")


def test_refused_import_line_that_would_lose_a_statement() -> None:
    present = _present("from m import A; LIMIT = 5")
    _refused(
        _with_imports(present, imp("m", "B")),
        "placement_not_faithful",
        "expected_tree",
    )


def test_refused_two_leading_strings_for_a_target_without_docstring() -> None:
    answer = 'def decide(value: int) -> int:\n    """one"""\n    """two"""\n    return value\n'
    _refused(_body(_SMALL, answer), "placement_not_faithful", "expected_tree")


def test_refused_repeated_name_that_a_merge_would_drop() -> None:
    present = _present("from m import A, A")
    _refused(
        _with_imports(present, imp("m", "B")),
        "placement_not_faithful",
        "expected_tree",
    )


@pytest.mark.parametrize(
    "present_name",
    ["a" + "1" * 5000, "a" + "0" * 5000, "a" + "0" * 5000 + "1"],
    ids=["digits", "all_zero", "zero_prefixed"],
)
def test_refused_digit_run_too_long_to_order(present_name: str) -> None:
    present = _present(f"from m import {present_name}")
    _refused(
        _with_imports(present, imp("m", "B")),
        "placement_not_faithful",
        "expected_tree",
    )


def test_placement_short_all_zero_digit_run() -> None:
    present = _present("from m import a000")
    assert "    a000,\n" in _accepted(_with_imports(present, imp("m", "B")))[H]


def test_refused_splice_that_does_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    handler = importlib.import_module(HANDLER)
    monkeypatch.setattr(handler, "lines_replaced", lambda source, *_: source)
    _refused(_body(_SMALL, _GOOD), "placement_not_faithful", "expected_tree")


def test_refused_split_of_an_import_line_nobody_asked_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler = importlib.import_module(HANDLER)
    monkeypatch.setattr(
        handler,
        "import_line_merged",
        lambda source, _: source.replace(
            "from m import A, B\n", "from m import A\nfrom m import B\n"
        ),
    )
    present = _present("from m import A, B")
    _refused(
        _with_imports(present, imp("m", "A")),
        "placement_not_faithful",
        "expected_tree",
    )


def test_refused_when_the_comparison_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    handler = importlib.import_module(HANDLER)

    def broken(*_: object) -> object:
        raise RecursionError

    monkeypatch.setattr(handler, "expected_tree", broken)
    _refused(_body(_SMALL, _GOOD), "placement_not_faithful", "expected_tree")


def test_refused_when_the_symbol_table_cannot_be_built(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_: object) -> object:
        raise MemoryError

    monkeypatch.setattr(symtable, "symtable", broken)
    _refused(
        _with_imports(_present("from m import A"), imp("m", "B")),
        "placement_not_faithful",
        "expected_tree",
    )


def test_refused_second_file_leaves_no_text_for_the_first() -> None:
    item = case(
        "c",
        {S: "class Z:\n    pass\n", H: _present("from m import A; LIMIT = 5")},
        [
            shared("class T:\n    pass\n", "T", before_class="Z"),
            body(imports=(imp("m", "B"),)),
        ],
        {"a": _GOOD},
    )
    _refused(item, "placement_not_faithful", "expected_tree")


# --- the answer as received -----------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        one("    raise NotImplementedError()"),
        one('    raise NotImplementedError("later")'),
        one("    raise NotImplementedError from None"),
        one("    raise NotImplementedError() from None"),
        one("    raise builtins.NotImplementedError"),
        one("    pass"),
        one("    ..."),
        one('    """Only a docstring."""'),
        one("    pass\n    raise NotImplementedError"),
        "def decide(value: int) -> int: pass\n",
        "def decide(value: int) -> int: ...\n",
        "def decide(value: int) -> int: raise NotImplementedError()\n",
    ],
    ids=[
        "called",
        "with_message",
        "from_none",
        "called_from_none",
        "attribute",
        "pass",
        "ellipsis",
        "docstring_only",
        "pass_then_raise",
        "one_line_pass",
        "one_line_ellipsis",
        "one_line_raise",
    ],
)
def test_refused_answer_that_is_still_open(answer: str) -> None:
    _refused(_body(_SMALL, answer), "answer_still_open")


def test_placement_conditional_raise_with_a_return() -> None:
    answer = text(
        "def decide(value: int) -> int:",
        "    if value < 0:",
        "        raise NotImplementedError",
        "    return value",
    )
    assert "raise NotImplementedError" in _accepted(_body(_SMALL, answer))[H]


_DEFAULT = 'def decide(value: str = """a\n    b""") -> int:\n'


def test_placement_literal_default_in_an_indented_answer() -> None:
    present = _DEFAULT + "    raise NotImplementedError\n"
    answer = '```\n    def decide(value: str = """a\n    b""") -> int:\n        return 1\n```\n'
    assert _accepted(_body(present, answer))[H] == _DEFAULT + "    return 1\n"


def test_refused_literal_default_that_only_the_cleaning_makes_equal() -> None:
    present = (
        'def decide(value: str = """a\nb""") -> int:\n    raise NotImplementedError\n'
    )
    answer = '```\n    def decide(value: str = """a\n    b""") -> int:\n        return 1\n```\n'
    _refused(_body(present, answer), "answer_signature_differs")


def test_placement_texts_that_differ_only_by_formatting() -> None:
    answer = text(
        "def decide( value : int )->int:",
        "    # doubled",
        "    return value*2",
    )
    assert _accepted(_body(_SMALL, answer))[H] == one(
        "    # doubled\n    return value*2"
    )


def test_placement_async_and_decorated_target() -> None:
    present = text(
        "@cache", "async def decide() -> int:", "    raise NotImplementedError"
    )
    answer = text("@cache", "async def decide() -> int:", "    return 1")
    present = "from functools import cache\n\n\n" + present
    assert _accepted(_body(present, answer))[H].endswith("    return 1\n")


def test_placement_only_the_top_level_function_of_that_name() -> None:
    nested = text(
        "",
        "",
        "def outer() -> None:",
        "    def decide() -> None:",
        "        raise NotImplementedError",
    )
    returned = _accepted(_body(OPEN + nested, _GOOD))[H]
    assert "        raise NotImplementedError\n" in returned
    assert "        return None\n" in returned


def test_placement_open_and_fill_one_function_in_one_request() -> None:
    item = case(
        "c",
        {H: "class Z:\n    pass\n"},
        [
            opened(
                _SMALL,
                before_class="Z",
            ),
            body(),
        ],
        {"a": _GOOD},
    )
    assert _accepted(item)[H].startswith(_GOOD)


def test_placement_identical_replacement_gives_no_file() -> None:
    item = _body(
        one("    return value * 2"),
        _GOOD,
        replaces_sha256_of="    return value * 2\n",
    )
    result = call(request_of(item))
    assert result.refusal is None
    assert result.files == ()
    assert result.ranges == ()
    assert result.digest != ""


def test_refused_identical_replacement_with_an_unresolved_name() -> None:
    present = one("    return missing")
    item = _body(present, present, replaces_sha256_of="    return missing\n")
    _refused(item, "unresolved_name")


def test_placement_import_inside_the_answer_function_is_kept() -> None:
    answer = one("    import os\n    return len(os.sep)")
    assert "    import os\n" in _accepted(_body(_SMALL, answer))[H]


# --- rules that had code but no check --------------------------------------------


def test_refused_answer_named_twice() -> None:
    data = request_data(_body(_SMALL, _GOOD))
    data["answers"] += data["answers"]
    models = importlib.import_module(MODELS)
    result = call(models.ModelFramePlaceComputeRequest.model_validate(data))
    assert result.refusal is not None
    assert result.refusal.reason.value == "answer_named_twice"


@pytest.mark.parametrize(
    "line", ["import ModelB", "import os as ModelB"], ids=["plain", "alias"]
)
def test_refused_name_bound_by_an_import_statement(line: str) -> None:
    present = _present(line, "from m import A")
    _refused(_with_imports(present, imp("m", "ModelB")), "import_conflict")


def test_refused_two_wanted_imports_of_one_name() -> None:
    present = _present("from m import A", "from n import C")
    _refused(
        _with_imports(present, imp("m", "B"), imp("n", "B")),
        "import_conflict",
    )


def test_placement_only_the_changed_files_are_returned() -> None:
    item = case("c", {S: "class Z:\n    pass\n", H: _SMALL}, [body()], {"a": _GOOD})
    assert list(_accepted(item)) == [H]


# --- imports already there ------------------------------------------------------


def test_placement_identical_alias_alone_leaves_the_line() -> None:
    present = _present("from m import A as B")
    returned = _accepted(_with_imports(present, imp("m", "A", "B")))[H]
    assert returned.startswith("from m import A as B\n\n\n")


def test_placement_present_alias_and_a_new_plain_name() -> None:
    present = _present("from m import A as B", "from m import C")
    returned = _accepted(_with_imports(present, imp("m", "A", "B"), imp("m", "D")))[H]
    assert returned.count("from m import A as B\n") == 1
    assert "from m import (\n    C,\n    D,\n)\n" in returned


def test_refused_alias_of_another_name() -> None:
    present = _present("from m import B as X")
    _refused(_with_imports(present, imp("m", "A", "X")), "import_conflict")


def test_refused_module_without_a_line_to_add_to() -> None:
    _refused(_with_imports(_SMALL, imp("absent", "B")), "import_line_missing")


# --- names the request binds -----------------------------------------------------


@pytest.mark.parametrize(
    "lines",
    [
        ("match 1:", "    case ModelB:", "        pass"),
        ("def g(x: int = (ModelB := 0)) -> None:", "    return None"),
        (
            "def d(x: object) -> None:",
            "    return None",
            "",
            "",
            "@d((ModelB := 0))",
            "def g() -> None:",
            "    return None",
        ),
        ("Y = [(ModelB := i) for i in range(2)]",),
        ("def g() -> None:", "    global ModelB", "    ModelB = 1"),
        ("def g() -> int:", "    global ModelB", "    return ModelB"),
        ("Y = [ModelB for ModelB in range(2)]",),
    ],
    ids=[
        "match",
        "default",
        "decorator",
        "comprehension",
        "global_write",
        "declared",
        "comprehension_variable",
    ],
)
def test_refused_requested_import_bound_elsewhere(lines: tuple[str, ...]) -> None:
    present = _present("from m import A", "", "", *lines)
    item = _with_imports(present, imp("m", "ModelB"))
    result = call(request_of(item))
    assert result.refusal is not None
    assert result.refusal.reason.value == "import_conflict"
    assert result.files == ()


@pytest.mark.parametrize(
    "lines",
    [
        ("def g() -> object:", "    return ModelB"),
        ("def g() -> int:", "    ModelB = 1", "    return ModelB"),
        ("def g() -> object:", "    from x import ModelB", "", "    return ModelB"),
    ],
    ids=["reads", "binds_locally", "imports_locally"],
)
def test_placement_function_that_only_reads_or_binds_locally(
    lines: tuple[str, ...],
) -> None:
    present = _present("from m import A", "", "", *lines)
    assert "    ModelB,\n" in _accepted(_with_imports(present, imp("m", "ModelB")))[H]


def _insert(source: str, name: str, present: str, **more: Any) -> dict[str, Any]:
    item = shared(source, name, before_class="Z", **more)
    return case("c", {S: present}, [item])


_Z = "class Z:\n    pass\n"
_THING = "class Thing:\n    pass\n"


@pytest.mark.parametrize(
    "present",
    [
        "from m import Thing\n\n\n" + _Z,
        _Z + "\n\nThing = 1\n",
        _Z + "\n\ndel Thing\n",
        _Z + "\n\ndef g() -> None:\n    global Thing\n    from x import Thing\n",
    ],
    ids=["imported", "assigned_later", "deleted_later", "global_import"],
)
def test_refused_inserted_class_whose_name_is_taken(present: str) -> None:
    _refused(_insert(_THING, "Thing", present), "import_conflict", "binding")


def test_placement_inserted_class_beside_a_local_import() -> None:
    present = (
        _Z + "\n\ndef g() -> object:\n    from x import Thing\n\n    return Thing\n"
    )
    assert _accepted(_insert(_THING, "Thing", present))[S].startswith(_THING)


@pytest.mark.parametrize("operation", ["function", "class"])
def test_refused_inserted_definition_under_a_requested_import(operation: str) -> None:
    present = "from m import A\n\n\n" + _Z
    wanted = (imp("m", "ModelB"),)
    if operation == "function":
        source = "def ModelB() -> None:\n    raise NotImplementedError\n"
        item = case(
            "c",
            {S: present},
            [opened(source, "ModelB", S, before_class="Z", imports=wanted)],
        )
    else:
        item = _insert("class ModelB:\n    pass\n", "ModelB", present, imports=wanted)
    result = call(request_of(item))
    assert result.refusal is not None
    assert result.refusal.reason.value == "import_conflict"
    assert result.files == ()


@pytest.mark.parametrize("first", ["class", "function"])
def test_refused_class_and_walrus_default_of_one_name(first: str) -> None:
    made = shared("class A:\n    pass\n", "A", before_class="Z")
    walrus = opened(
        "def f(x: int = (A := 0)) -> int:\n    raise NotImplementedError\n",
        "f",
        S,
        before_class="Z",
    )
    order = [made, walrus] if first == "class" else [walrus, made]
    item = case("c", {S: _Z}, order)
    result = call(request_of(item))
    assert result.refusal is not None
    assert result.refusal.reason.value == "import_conflict"
    assert result.files == ()


def test_refused_signature_is_judged_on_the_answer_as_received(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler = importlib.import_module(HANDLER)
    monkeypatch.setattr(handler, "dedented_outside_literals", textwrap.dedent)
    present = (
        'def decide(value: str = """a\nb""") -> int:\n    raise NotImplementedError\n'
    )
    answer = '```\n    def decide(value: str = """a\n    b""") -> int:\n        return 1\n```\n'
    _refused(_body(present, answer), "answer_signature_differs")


def test_refused_name_written_under_global_in_a_scope_below() -> None:
    handler = importlib.import_module(HANDLER)
    source = "def g() -> None:\n    global Thing\n    Thing = 1\n"
    assert handler.bound_elsewhere(source, "src/pkg/a.py", (), ("Thing",)) == "Thing"
