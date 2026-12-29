# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every name a written file uses is bound in it, imported, or refused by name (OMN-28641 AC5).

One case for each kind of name. The frame and the complete module of every case are imported from an empty folder and
strictly type checked together.
"""

from __future__ import annotations

import builtins
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from omnimarket.handlers.python_names import bound_and_read
from omnimarket.models.model_code_job import EnumCodeNodeKind
from omnimarket.nodes.node_node_frame_compute.handlers import (
    handler_node_frame_compute as frame_module,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelNodeFrameComputeRequest,
    ModelNodeFrameComputeResult,
)
from tests.nodes.node_node_frame_compute.test_whole_module_from_answers import (
    _HEAD,
    _ROOT,
    _run,
    _write,
)
from tests.nodes.node_node_frame_compute.test_whole_module_from_answers_rules import (
    _reducer_refusals,
)

_PICK = "def pick(self, x: int) -> int: ..."
_HEADER = "def pick(x: int) -> int:\n"
_UNPLACED = "a name the frame cannot place"

_RECORD = "class Cart(BaseModel):\n    owner: str\n"
_NAMED_WARNING = "class Warning(BaseModel):\n    text: str\n"
_ENUM_WARNING = 'class Warning(StrEnum):\n    LOW = "low"\n'


@dataclass(frozen=True)
class _Case:
    lines: tuple[str, ...]
    imports: str = ""
    before: str = ""
    methods: str = _PICK
    header: str = _HEADER
    wanted: str = ""


_CASES: dict[str, _Case] = {
    "record": _Case(
        ("return len(Cart(owner=str(x)).owner)",),
        before=_RECORD,
        wanted="    Cart,\n",
    ),
    "enum": _Case(
        ("return len(Phase.LOW)",),
        imports="from enum import StrEnum\n",
        before='class Phase(StrEnum):\n    LOW = "low"\n',
        wanted="    Phase,\n",
    ),
    "record_named_like_a_builtin": _Case(
        ("return len(Warning(text=str(x)).text)",),
        before=_NAMED_WARNING,
        wanted="    Warning,\n",
    ),
    "enum_named_like_a_builtin": _Case(
        ("return len(Warning.LOW)",),
        imports="from enum import StrEnum\n",
        before=_ENUM_WARNING,
        wanted="    Warning,\n",
    ),
    "quoted_record_named_like_a_builtin": _Case(
        ('held: list["Warning"] = []', "return len(held) + x"),
        before=_NAMED_WARNING,
        wanted="    Warning,\n",
    ),
    "record_named_like_a_builtin_in_a_signature": _Case(
        ("return len(w.text)",),
        before=_NAMED_WARNING,
        methods="def pick(self, w: Warning) -> int: ...",
        header="def pick(w: Warning) -> int:\n",
        wanted="    Warning,\n",
    ),
    "exception_of_the_language": _Case(
        ("if x < 0:", "    raise ValueError(str(x))", "return x"),
    ),
    "exception_of_another_module": _Case(
        ("if x < 0:", "    raise InvalidOperation(str(x))", "return x"),
        imports="from decimal import InvalidOperation\n",
        wanted="from decimal import (\n    InvalidOperation,\n)\n",
    ),
    "alias": _Case(
        ("return Exact(x).adjusted()",),
        imports="from decimal import Decimal as Exact\n",
        wanted="from decimal import Decimal as Exact\n",
    ),
    "optional": _Case(
        ("y: Optional[int] = x", "return y or 0"),
        imports="from typing import Optional\n",
        wanted="    Optional,\n",
    ),
    "optional_of_a_record_in_a_signature": _Case(
        ("return 0 if cart is None else len(cart.owner)",),
        before=_RECORD,
        methods="def pick(self, cart: Cart | None) -> int: ...",
        header="def pick(cart: Cart | None) -> int:\n",
        wanted="    Cart,\n",
    ),
    "union": _Case(
        ("y: Union[int, str] = x", "return len(str(y))"),
        imports="from typing import Union\n",
        wanted="    Union,\n",
    ),
    "tuple": _Case(
        ("return len(carts)",),
        before=_RECORD,
        methods="def pick(self, carts: tuple[Cart, ...]) -> int: ...",
        header="def pick(carts: tuple[Cart, ...]) -> int:\n",
        wanted="    Cart,\n",
    ),
    "mapping": _Case(
        ("held: Mapping[str, Decimal] = {}", "return len(held) + x"),
        imports="from collections.abc import Mapping\nfrom decimal import Decimal\n",
        wanted="    Mapping,\n",
    ),
    "callable": _Case(
        ("step: Callable[[int], int] = abs", "return step(x)"),
        imports="from collections.abc import Callable\n",
        wanted="    Callable,\n",
    ),
    "literal": _Case(
        ('word: Literal["nowhere"] = "nowhere"', "return len(word) + x"),
        imports="from typing import Literal\n",
        wanted="    Literal,\n",
    ),
    "literal_by_another_name": _Case(
        ('word: One["nowhere"] = "nowhere"', "return len(word) + x"),
        imports="from typing import Literal as One\n",
        wanted="from typing import Literal as One\n",
    ),
    "annotated_note": _Case(
        ('y: Annotated[int, "nowhere"] = x', "return y"),
        imports="from typing import Annotated\n",
        wanted="    Annotated,\n",
    ),
    "type_of_another_module": _Case(
        ("y: decimal.Decimal = decimal.Decimal(x)", "return int(y)"),
        imports="import decimal\n",
        wanted="import decimal\n",
    ),
    "quoted_type_of_another_module": _Case(
        ('held: list["decimal.Decimal"] = []', "return len(held) + x"),
        imports="import decimal\n",
        wanted="import decimal\n",
    ),
    "quoted_once_inside": _Case(
        ('held: list["Decimal"] = []', "return len(held) + x"),
        imports="from decimal import Decimal\n",
        wanted="    Decimal,\n",
    ),
    "quoted_beside_a_type": _Case(
        ('held: dict[str, "Decimal"] = {}', "return len(held) + x"),
        imports="from decimal import Decimal\n",
        wanted="    Decimal,\n",
    ),
    "quoted_twice": _Case(
        ("held: \"list['Decimal']\" = []", "return len(held) + x"),
        imports="from decimal import Decimal\n",
        wanted="    Decimal,\n",
    ),
    "quoted_in_an_annotated_type": _Case(
        (
            'y: Annotated["Decimal", "nowhere"] | None = None',
            "return x if y is None else int(y)",
        ),
        imports="from decimal import Decimal\nfrom typing import Annotated\n",
        wanted="    Decimal,\n",
    ),
    "quoted_in_a_cast": _Case(
        ('return int(cast("Decimal", x))',),
        imports="from decimal import Decimal\nfrom typing import cast\n",
        wanted="    Decimal,\n",
    ),
    "quoted_in_an_argument": _Case(
        ('def one(y: list["Decimal"]) -> int:', "    return len(y)", "return one([])"),
        imports="from decimal import Decimal\n",
        wanted="    Decimal,\n",
    ),
    "quoted_class_of_the_body": _Case(
        ("class Row:", "    n = 1", 'held: list["Row"] = [Row()]', "return len(held)"),
    ),
    "default_value": _Case(
        ("def one(y: int = floor(1.5)) -> int:", "    return y", "return one() + x"),
        imports="from math import floor\n",
        wanted="    floor,\n",
    ),
    "default_value_of_a_record_named_like_a_builtin": _Case(
        (
            'def one(w: Warning = Warning(text="a")) -> str:',
            "    return w.text",
            "return len(one()) + x",
        ),
        before=_NAMED_WARNING,
        wanted="    Warning,\n",
    ),
    "return_type": _Case(
        ('def one() -> "Decimal":', "    return Decimal(x)", "return int(one())"),
        imports="from decimal import Decimal\n",
        wanted="    Decimal,\n",
    ),
    "quoted_return_of_a_nested_async_function": _Case(
        ('async def later() -> "Cart":', "    raise ValueError(str(x))", "return x"),
        before=_RECORD,
        wanted="    Cart,\n",
    ),
    "return_type_of_a_decision": _Case(
        ('return Warning(text="a")',),
        before=_NAMED_WARNING,
        methods="def pick(self, x: int) -> Warning: ...",
        header="def pick(x: int) -> Warning:\n",
        wanted="    Warning,\n",
    ),
    "datetime_of_a_signature_without_an_import": _Case(
        ("return when.year",),
        methods="def pick(self, when: datetime) -> int: ...",
        header="def pick(when: datetime) -> int:\n",
        wanted="from datetime import (\n    datetime,\n)\n",
    ),
}


def _stem(name: str) -> str:
    return "".join(part.title() for part in name.split("_"))


def _compute(case: _Case, node_name: str) -> ModelNodeFrameComputeResult:
    source = (
        "from __future__ import annotations\n\n"
        "from typing import Protocol\nfrom pydantic import BaseModel\n"
        f"{case.imports}\n\n{case.before}\n\n"
        f"class Rules(Protocol):\n    {case.methods}\n"
    )
    body = case.header + "".join(f"    {line}\n" for line in case.lines)
    return _run(
        ModelNodeFrameComputeRequest.model_validate(
            {
                "node_name": node_name,
                "node_kind": EnumCodeNodeKind.COMPUTE,
                "protocol_name": "Rules",
                "protocol_source": source,
                "package_root": _ROOT,
                "bodies": [{"name": "pick", "source": body}],
            }
        )
    )


def _refusals(result: ModelNodeFrameComputeResult) -> list[tuple[str, str, str]]:
    assert result.files == ()
    assert result.complete_files == ()
    return [(r.method, r.parameter, r.reason) for r in result.refusals]


def _unbound(content: str, declared: frozenset[str]) -> set[str]:
    """The names a file reads that it neither binds nor may take from the language."""
    found = bound_and_read(content.replace("from __future__ import annotations\n", ""))
    assert found is not None
    bound, read = found
    return {
        name
        for name in read - bound
        if not name.startswith("__")
        and (name in declared or not hasattr(builtins, name))
    }


@dataclass(frozen=True)
class _Written:
    root: Path
    results: dict[str, ModelNodeFrameComputeResult]
    typed: str


@pytest.fixture(scope="module")
def whole_module_cases(tmp_path_factory: pytest.TempPathFactory) -> _Written:
    """Every case written, the frame and the complete module each in a folder of its own, checked in one run."""
    root = tmp_path_factory.mktemp("cases")
    results: dict[str, ModelNodeFrameComputeResult] = {}
    for name, case in _CASES.items():
        for form in ("Frame", "Whole"):
            result = _compute(case, f"{_stem(name)}{form}")
            results[f"{name}:{form}"] = result
            chosen = result.files if form == "Frame" else result.complete_files
            _write(root, {f.relative_path: f.content for f in chosen})
    mypy = [sys.executable, "-m", "mypy", "--strict", "--config-file", "/dev/null"]
    typed = subprocess.run(
        [*mypy, "--no-incremental", "-p", _ROOT],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return _Written(root, results, typed.stdout + typed.stderr)


def _python(root: Path, code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", f"import sys; sys.path.insert(0, '.'); {code}"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.unit
@pytest.mark.parametrize("form", ["Frame", "Whole"])
@pytest.mark.parametrize("name", sorted(_CASES))
def test_the_written_package_is_imported_and_typed(
    whole_module_cases: _Written, name: str, form: str
) -> None:
    result = whole_module_cases.results[f"{name}:{form}"]
    assert result.refusals == ()
    stem = frame_module.stem_text(f"{_stem(name)}{form}")
    package = f"{_ROOT}/node_{stem}/"
    faults = [line for line in whole_module_cases.typed.splitlines() if package in line]
    assert faults == []
    run = _python(
        whole_module_cases.root,
        f"import {_ROOT}.node_{stem}.handlers.handler_{stem}",
    )
    assert run.returncode == 0, run.stderr
    declared = frozenset({result.request_model, result.result_model})
    if "class Warning" in _CASES[name].before:
        declared |= {"Warning"}
    chosen = result.files if form == "Frame" else result.complete_files
    for item in chosen:
        assert _unbound(item.content, declared) == set(), item.relative_path


@pytest.mark.unit
@pytest.mark.parametrize("name", sorted(n for n, c in _CASES.items() if c.wanted))
def test_the_complete_module_imports_the_name(
    whole_module_cases: _Written, name: str
) -> None:
    result = whole_module_cases.results[f"{name}:Whole"]
    files = {f.relative_path: f.content for f in result.complete_files}
    assert _CASES[name].wanted in files[result.handler_path]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("name", "given", "expected"),
    [
        ("record_named_like_a_builtin", "x=12", "2"),
        ("enum_named_like_a_builtin", "x=1", "3"),
    ],
)
def test_the_body_runs_with_the_class_named_like_a_builtin(
    whole_module_cases: _Written, name: str, given: str, expected: str
) -> None:
    node = f"{_stem(name)}Whole"
    stem = frame_module.stem_text(node)
    run = _python(
        whole_module_cases.root,
        f"from {_ROOT}.node_{stem}.handlers.handler_{stem} import Handler{node} as H;"
        f"from {_ROOT}.node_{stem}.models.model_{stem} import Model{node}Request as R;"
        f"print(H().handle(R({given})).pick)",
    )
    assert run.stdout.strip() == expected, run.stderr


@pytest.mark.unit
@pytest.mark.parametrize(
    ("lines", "imports", "name"),
    [
        (('held: list["Decimal"] = []', "return len(held)"), "", "Decimal"),
        (('held: dict[str, "Decimal"] = {}', "return len(held)"), "", "Decimal"),
        (("held: \"list['Decimal']\" = []", "return len(held)"), "", "Decimal"),
        (("held: list[\"dict[str, 'Gone']\"] = []", "return x"), "", "Gone"),
        (('return int(cast("Gone", x))',), "from typing import cast\n", "Gone"),
        (('return int(typing.cast("Gone", x))',), "import typing\n", "Gone"),
        (("def one() -> list['Gone']:", "    return []", "return x"), "", "Gone"),
        (
            ("y: Annotated['Gone', 'note'] = x", "return x"),
            "from typing import Annotated\n",
            "Gone",
        ),
    ],
    ids=["inside", "beside", "twice", "deep", "cast", "dotted", "return", "annotated"],
)
def test_whole_module_refuses_a_quoted_name_nothing_imports(
    lines: tuple[str, ...], imports: str, name: str
) -> None:
    result = _compute(_Case(lines, imports=imports), "Refused")
    assert _refusals(result) == [("pick", name, _UNPLACED)]


@pytest.mark.unit
def test_whole_module_leaves_a_text_of_another_cast_alone() -> None:
    lines = ('return cast("nowhere", x)',)
    case = _Case(lines, imports="from operator import setitem as cast\n")
    assert _compute(case, "Other").refusals == ()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("before", "methods"),
    [
        ("class NotImplementedError(BaseModel):\n    text: str\n", _PICK),
        ("", "def NotImplementedError(self, x: int) -> int: ..."),
    ],
    ids=["record", "method"],
)
def test_whole_module_protocol_may_not_declare_the_name_the_frame_raises(
    before: str, methods: str
) -> None:
    case = _Case(("return x",), before=before, methods=methods)
    result = _compute(case, "Refused")
    assert [(m, r) for m, _, r in _refusals(result)] == [
        ("NotImplementedError", "a reserved name")
    ]


def _no_header(body: str, forms: frozenset[str] = frozenset()) -> str:
    return "from __future__ import annotations\n"


def _no_records(module: str, names: list[str]) -> str:
    return ""


@pytest.mark.unit
@pytest.mark.parametrize(
    ("writer", "replacement", "name"),
    [
        ("models_header", _no_header, "BaseModel"),
        ("records_import_text", _no_records, "ModelRefusedRequest"),
    ],
    ids=["models", "handler"],
)
def test_whole_module_file_that_lacks_an_import_is_not_given_out(
    monkeypatch: pytest.MonkeyPatch,
    writer: str,
    replacement: Callable[..., str],
    name: str,
) -> None:
    monkeypatch.setattr(frame_module, writer, replacement)
    case = _Case(
        ("return len(cart.owner)",),
        before=_RECORD,
        methods="def pick(self, cart: Cart) -> int: ...",
        header="def pick(cart: Cart) -> int:\n",
    )
    assert _refusals(_compute(case, "Refused")) == [("", name, _UNPLACED)]


@pytest.mark.unit
def test_whole_module_result_record_with_a_fourth_field_is_refused() -> None:
    head = _HEAD.replace(
        "    intents: tuple[Order, ...]\n",
        "    intents: tuple[Order, ...]\n    n: int\n",
    )
    assert head != _HEAD
    assert _reducer_refusals(head=head) == [
        ("Outcome", "", "a result holds row, intents and reason")
    ]


@pytest.mark.unit
def test_whole_module_file_that_lacks_a_declared_builtin_name_is_not_given_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    written = frame_module.records_import_text

    def without_warning(module: str, names: list[str]) -> str:
        return written(module, [name for name in names if name != "Warning"])

    monkeypatch.setattr(frame_module, "records_import_text", without_warning)
    case = _Case(
        ("return len(w.text)",),
        before=_NAMED_WARNING,
        methods="def pick(self, w: Warning) -> int: ...",
        header="def pick(w: Warning) -> int:\n",
    )
    assert _refusals(_compute(case, "Refused")) == [("", "Warning", _UNPLACED)]
