# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The rules of the whole module that the first checks leave open (OMN-28641 AC5).

Each refusal is asserted by method, parameter and reason; each written module is judged by the pinned ruff.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

from omnimarket.models.model_code_job import EnumCodeNodeKind
from omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_compute import (
    HandlerNodeFrameCompute,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelNodeFrameComputeRequest,
    ModelNodeFrameComputeResult,
)
from tests.nodes.node_node_frame_compute.test_whole_module_from_answers import (
    _BODIES,
    _HEAD,
    _METHODS,
    _ROLES,
    _ROOT,
    _complete,
    _request,
    _run,
    _write,
)

_PICK = "def pick(self, x: int) -> int: ..."
_BODY = "def pick(x: int) -> int:\n    return x\n"


def _compute(
    *,
    body: str | None = _BODY,
    imports: str = "",
    before: str = "",
    methods: str = _PICK,
    bodies: dict[str, str] | None = None,
    kind: EnumCodeNodeKind = EnumCodeNodeKind.COMPUTE,
    roles: dict[str, str] | None = None,
) -> ModelNodeFrameComputeResult:
    source = (
        "from __future__ import annotations\n\n"
        f"from typing import Protocol\n{imports}\n\n{before}\n\n"
        f"class Rules(Protocol):\n    {methods}\n"
    )
    given = bodies if bodies is not None else ({"pick": body} if body else {})
    facts: dict[str, object] = {
        "node_name": "Picker",
        "node_kind": kind,
        "protocol_name": "Rules",
        "protocol_source": source,
        "package_root": _ROOT,
        "bodies": [{"name": n, "source": s} for n, s in given.items()],
    }
    if roles is not None:
        facts["versioned_reducer"] = roles
    return HandlerNodeFrameCompute().handle(
        ModelNodeFrameComputeRequest.model_validate(facts)
    )


def _refusals(result: ModelNodeFrameComputeResult) -> list[tuple[str, str, str]]:
    assert result.files == ()
    assert result.complete_files == ()
    return [(r.method, r.parameter, r.reason) for r in result.refusals]


def _module(result: ModelNodeFrameComputeResult) -> str:
    assert result.refusals == ()
    return _complete(result)[result.handler_path]


def _using(expression: str) -> str:
    return f"def pick(x: int) -> int:\n    return {expression}\n"


# --- strict records and the constrained field forms

_PYDANTIC = (
    "from typing import Annotated\n"
    "from pydantic import AwareDatetime, ConfigDict, Field\n"
)


def _record(lines: str, imports: str = _PYDANTIC) -> ModelNodeFrameComputeResult:
    body = "".join(f"    {line}\n" for line in lines.splitlines())
    return _compute(body=None, imports=imports, before=f"class Row:\n{body}")


@pytest.mark.unit
@pytest.mark.parametrize(
    "lines",
    [
        "model_config = ConfigDict(strict=False)\nn: int",
        "model_config = ConfigDict(strict=True, frozen=True)\nn: int",
        "n: int\nmodel_config = ConfigDict(strict=True)",
        "model_config: dict[str, bool] = {}\nn: int",
    ],
)
def test_another_record_config_is_refused(lines: str) -> None:
    assert _refusals(_record(lines)) == [
        ("Row", "model_config", "a record config the frame does not know")
    ]


@pytest.mark.unit
def test_a_config_dict_of_another_origin_is_refused() -> None:
    result = _record("model_config = ConfigDict(strict=True)\nn: int", imports="")
    assert _refusals(result) == [
        ("Row", "model_config", "a record config the frame does not know")
    ]


@pytest.mark.unit
@pytest.mark.parametrize(
    "annotation",
    [
        "Annotated[str, Field(min_length=0)]",
        "Annotated[str, Field(max_length=4)]",
        "Annotated[int, Field(min_length=1)]",
        "tuple[Annotated[str, Field(min_length=1)], ...]",
    ],
)
def test_another_annotated_form_is_refused(annotation: str) -> None:
    assert _refusals(_record(f"name: {annotation}")) == [
        ("Row", "name", "a constraint the frame does not know")
    ]


@pytest.mark.unit
def test_another_pydantic_type_keeps_its_reason() -> None:
    result = _record("n: PositiveInt", imports="from pydantic import PositiveInt\n")
    assert _refusals(result) == [("Row", "n", "a type the tables do not know")]


@pytest.mark.unit
def test_a_record_without_the_statement_is_written_as_before() -> None:
    result = _record("name: Annotated[str, Field(min_length=2)] | None = None")
    assert result.refusals == ()
    models = {f.relative_path: f.content for f in result.files}[result.models_path]
    assert 'model_config = ConfigDict(frozen=True, extra="forbid")\n' in models
    assert "strict=True" not in models
    assert "from typing import Annotated\n" in models
    assert "from pydantic import BaseModel, ConfigDict, Field\n" in models


# --- the bodies

_ONE_FUNCTION = "a body is one function named like its decision"
_SIGNATURE = "a body with another signature"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("def pick(:\n", "a body that does not parse"),
        ("def pick(x: int) -> int:\n    nonlocal y\n", "a body that does not parse"),
        (_BODY + "N = 1\n", _ONE_FUNCTION),
        ("# a note\n" + _BODY, _ONE_FUNCTION),
        ("\x0c\x0c# a note\n" + _BODY, _ONE_FUNCTION),
        (_BODY.replace("def pick", "def other"), _ONE_FUNCTION),
        ("async " + _BODY, _ONE_FUNCTION),
        (_BODY.replace("x: int", "y: int"), _SIGNATURE),
        (_BODY.replace("x: int", "x: int = 1"), _SIGNATURE),
        (_BODY.replace("x: int", "*, x: int"), _SIGNATURE),
        (_BODY.replace("-> int", "-> str"), _SIGNATURE),
        ("@cache\n" + _BODY, _SIGNATURE),
        (
            _using("x").replace("    return", "    import os\n    return"),
            "a body that imports",
        ),
    ],
)
def test_a_body_of_another_form_is_refused(body: str, reason: str) -> None:
    assert _refusals(_compute(body=body)) == [("pick", "", reason)]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("bodies", "refusal"),
    [
        (
            [("pick", _BODY), ("pick", _BODY)],
            ("pick", "", "two bodies for one decision"),
        ),
        ([("pick", _BODY), ("drop", _BODY)], ("drop", "", "a body for no decision")),
    ],
)
def test_bodies_that_do_not_match_the_decisions_are_refused(
    bodies: list[tuple[str, str]], refusal: tuple[str, str, str]
) -> None:
    facts = {
        "node_name": "Picker",
        "node_kind": EnumCodeNodeKind.COMPUTE,
        "protocol_name": "Rules",
        "protocol_source": f"class Rules(Protocol):\n    {_PICK}\n",
        "bodies": [{"name": n, "source": s} for n, s in bodies],
    }
    result = _run(ModelNodeFrameComputeRequest.model_validate(facts))
    assert _refusals(result) == [refusal]


@pytest.mark.unit
def test_a_body_goes_in_unchanged_with_its_line_ends() -> None:
    body = "def pick(x: int) -> int:\r\n    return x  # the value\r\n"
    module = _module(_compute(body="\n" + body + "\n\n"))
    assert body.rstrip("\r\n") + "\n" in module


# --- the names a body reads


@pytest.mark.unit
@pytest.mark.parametrize(
    ("imports", "name", "reason"),
    [
        ("", "floor", "a name the frame cannot place"),
        ("from .near import floor\n", "floor", "a relative import"),
        (
            "from math import floor\nfrom numpy import floor\n",
            "floor",
            "a name with two meanings",
        ),
        ("from math import floor as pick\n", "pick", "a name with two meanings"),
    ],
)
def test_a_name_that_has_no_one_meaning_is_refused(
    imports: str, name: str, reason: str
) -> None:
    result = _compute(body=_using(f"{name}(x)"), imports=imports)
    assert _refusals(result) == [("pick", name, reason)]


@pytest.mark.unit
def test_the_first_name_by_position_is_refused() -> None:
    result = _compute(body=_using("zeta(x) + alpha(x)"))
    assert _refusals(result) == [("pick", "zeta", "a name the frame cannot place")]


@pytest.mark.unit
def test_a_quoted_annotation_is_imported() -> None:
    body = 'def pick(x: int) -> int:\n    y: "Decimal" = x\n    return int(y)\n'
    module = _module(_compute(body=body, imports="from decimal import Decimal\n"))
    assert "from decimal import (\n    Decimal,\n)\n" in module


@pytest.mark.unit
def test_a_builtin_name_the_source_imports_is_imported() -> None:
    module = _module(
        _compute(body=_using("pow(x, 2)"), imports="from math import pow\n")
    )
    assert "from math import (\n    pow,\n)\n" in module


@pytest.mark.unit
def test_an_import_nothing_reads_is_not_written() -> None:
    module = _module(_compute(imports="from math import floor\n"))
    assert "floor" not in module


_IMPORTS = """\
import os.path
import zlib as squeeze
import abc
from collections import abc as shapes
from collections import OrderedDict, deque, Counter
from math import floor, ceil, inf as endless, pi, tau
from re import IGNORECASE, DOTALL, Pattern, compile as build
from pydantic import TypeAdapter
import yaml
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from decimal import ROUND_HALF_EVEN, ROUND_DOWN, Decimal, InvalidOperation, localcontext, getcontext
from frames_under_test.shared import helper
"""


@pytest.mark.unit
def test_the_import_block_is_in_the_order_of_ruff(tmp_path: Path) -> None:
    names = [
        "os", "squeeze", "abc", "shapes", "OrderedDict", "deque", "Counter",
        "floor", "ceil", "endless", "pi", "tau", "IGNORECASE", "DOTALL",
        "Pattern", "build", "TypeAdapter", "yaml", "EnumCoreErrorCode",
        "ROUND_HALF_EVEN", "ROUND_DOWN", "Decimal", "InvalidOperation",
        "localcontext", "getcontext", "helper",
    ]  # fmt: skip
    body = _using(f"len(({', '.join(names)},))")
    result = _compute(body=body, imports=_IMPORTS)
    _module(result)
    _write(tmp_path, _complete(result))
    (tmp_path / _ROOT / "shared.py").write_text("helper = 1\n", encoding="utf-8")
    path = f"{_ROOT}/{result.handler_path}"
    written = (tmp_path / path).read_text(encoding="utf-8")
    ruff = [sys.executable, "-m", "ruff"]
    check = [*ruff, "check", "--isolated", "--no-cache", "--select=F401,F821,I"]
    run = subprocess.run(
        [*check, path],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    imports_only = written.split("\n\n\nclass ", 1)[0] + "\n"
    (tmp_path / "block.py").write_text(imports_only, encoding="utf-8")
    run = subprocess.run(
        [*ruff, "format", "--isolated", "--no-cache", "--diff", "block.py"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr


# --- the reducer over row, row version and event


def _reducer_refusals(
    methods: dict[str, str] | None = None,
    roles: dict[str, object] | None = None,
    head: str = _HEAD,
) -> list[tuple[str, str, str]]:
    bodies = {n: s for n, s in _BODIES.items() if n in (methods or _METHODS)}
    result = _run(_request(methods=methods, roles=roles, head=head, bodies=bodies))
    return _refusals(result)


def _method(name: str, old: str, new: str) -> dict[str, str]:
    assert old in _METHODS[name]
    return _METHODS | {name: _METHODS[name].replace(old, new)}


@pytest.mark.unit
@pytest.mark.parametrize(
    "role", ["row_fault", "event_fault", "first_refusal", "result_row", "intents"]
)
def test_a_role_that_names_no_method_is_refused(role: str) -> None:
    assert _reducer_refusals(roles=_ROLES | {role: "gone"}) == [
        ("gone", role, "no such method")
    ]


@pytest.mark.unit
def test_a_step_that_names_no_method_is_refused() -> None:
    steps = _ROLES["steps"] | {"take": "gone"}
    assert _reducer_refusals(roles=_ROLES | {"steps": steps}) == [
        ("gone", "steps", "no such method")
    ]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("method", "role", "old", "new"),
    [
        ("row_fault", "row_fault", "row: Slot", "slot: Slot"),
        ("event_fault", "event_fault", "-> Answer | None", "-> Answer"),
        ("first_refusal", "first_refusal", "event_fault: Answer | None", "event_fault: Answer"),
        ("row_after", "result_row", "stepped: Slot", "stepped: Slot | None"),
        ("orders", "intents", "row_version: str", "row_version: int"),
        ("recall", "steps", "event: Move", "event: Move | None"),
        ("take", "steps", "row: Slot, event: Move", "row: Slot, event: Move, n: int = 1"),
    ],
)  # fmt: skip
def test_a_rule_with_another_signature_is_refused(
    method: str, role: str, old: str, new: str
) -> None:
    assert _reducer_refusals(methods=_method(method, old, new)) == [
        (method, role, "a decision with another signature")
    ]


@pytest.mark.unit
def test_an_event_without_a_kind_is_refused() -> None:
    head = _HEAD.replace("    kind: Kind\n", "    kind: str\n")
    assert _reducer_refusals(head=head) == [
        ("Move", "kind", "an event declares its kind")
    ]


@pytest.mark.unit
def test_a_decision_for_no_kind_is_refused() -> None:
    steps = _ROLES["steps"] | {"lose": "drop"}
    assert _reducer_refusals(roles=_ROLES | {"steps": steps}) == [
        ("drop", "lose", "a decision for no kind")
    ]


@pytest.mark.unit
def test_a_method_without_a_rule_is_refused() -> None:
    extra = "    def spare(self, row: Slot) -> Slot: ...\n"
    assert _reducer_refusals(methods=_METHODS | {"spare": extra}) == [
        ("spare", "", "a method without a rule")
    ]


@pytest.mark.unit
def test_a_result_record_that_is_not_there_is_refused() -> None:
    assert _reducer_refusals(roles=_ROLES | {"result_record": "Gone"}) == [
        ("", "result_record", "no such record")
    ]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("head", "refusal"),
    [
        (
            _HEAD.replace("    intents: tuple[Order, ...]\n", "    intents: Order\n"),
            ("Outcome", "", "a result holds row, intents and reason"),
        ),
        (
            _HEAD.replace(
                "    reason: Answer\n\n\nclass Outcome",
                "    reason: Answer\n    n: int\n\n\nclass Outcome",
            ),
            ("Step", "", "a step holds row and reason"),
        ),
    ],
    ids=["result", "step"],
)
def test_a_record_of_the_reducer_with_another_shape_is_refused(
    head: str, refusal: tuple[str, str, str]
) -> None:
    assert head != _HEAD
    assert _reducer_refusals(head=head) == [refusal]


@pytest.mark.unit
def test_a_versioned_reducer_of_another_kind_is_refused() -> None:
    result = _compute(roles={"row_fault": "pick"})
    assert _refusals(result) == [
        ("", "versioned_reducer", "a versioned reducer is of the kind reducer")
    ]


@pytest.mark.unit
def test_the_first_refusal_skips_every_step(tmp_path: Path) -> None:
    result = _run(_request())
    tree = ast.parse(_module(result))
    handle = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "handle"
    )
    branch = next(n for n in handle.body if isinstance(n, ast.If))
    called = [
        ast.unparse(n.func)
        for statement in branch.body
        for n in ast.walk(statement)
        if isinstance(n, ast.Call)
    ]
    assert called == ["Step"]
    assert [type(n) for n in branch.orelse] == [ast.Match]


@pytest.mark.unit
def test_without_bodies_there_are_no_complete_files() -> None:
    result = _compute(body=None)
    assert result.refusals == ()
    assert result.files != ()
    assert result.complete_files == ()
