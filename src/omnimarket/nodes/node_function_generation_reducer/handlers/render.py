# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the program writes from the contract: signatures, stand-ins, test files and prompts."""

from __future__ import annotations

import ast
import textwrap
from collections.abc import Mapping, Sequence

from omnibase_core.enums.enum_context_factor import EnumContextFactor

from omnimarket.models.function_generation import (
    ModelDoneCheck,
    ModelFunctionSpec,
    ModelGenerationContract,
    ModelStatedCall,
    record_name,
)

_HEADER = "from __future__ import annotations\n\n"
_ADAPTER = "from pydantic import TypeAdapter as _TypeAdapter"
# What the stand-ins of a lone module share: the calls the running check states and the others seen.
_CALL_LOG = "_STATED: list = []\n_UNSTATED: list = []\n\n\n"
# Equal is not enough: every value and every value inside it has the expected type.
_SAME = """def _same(left, right):
    if type(left) is not type(right):
        return False
    if isinstance(left, (list, tuple)):
        return len(left) == len(right) and all(map(_same, left, right))
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same(left[k], right[k]) for k in left)
    fields = getattr(type(left), "model_fields", None)
    if fields is not None:
        return all(_same(getattr(left, k), getattr(right, k)) for k in fields) and left == right
    return left == right"""
# Reads a record's fields from the type itself.
_DESCRIBE = """def _describe(record):
    import enum
    import typing

    import pydantic

    def show(kind):
        return kind.__name__ if isinstance(kind, type) else str(kind)

    if isinstance(record, type) and issubclass(record, enum.Enum):
        kind, items = "enum", [f"{m.name}={m.value!r}" for m in record]
    elif isinstance(record, type) and issubclass(record, pydantic.BaseModel):
        kind = "model"
        items = [f"{n}: {show(f.annotation)}" for n, f in record.model_fields.items()]
    elif isinstance(record, type) and issubclass(record, tuple) and hasattr(record, "_fields"):
        kind = "named tuple"
        hints = typing.get_type_hints(record)
        items = [f"{n}: {show(hints.get(n, object))}" for n in record._fields]
    else:
        raise TypeError(f"{record!r} is no pydantic model, named tuple or enum")
    return record.__name__ + " (" + kind + "): " + ", ".join(items)"""
_UNPARSED = 'raise NotImplementedError("the answer did not parse")'

# Where the fixed example below was read from, so a question can name it.
EXEMPLAR_SOURCE = (
    "src/omnimarket/nodes/node_function_generation_reducer/handlers/render.py",
    "848485062a0ad143d3d2b7c048affb011358c3d4",
)
EXEMPLAR = """Example of a correct answer for another function:
signature: def clamp_low(value: int, floor: int) -> int:
rule: 1. Return value, or floor when value is under floor.
answer:
```python
return max(value, floor)
```"""


def function_source(spec: ModelFunctionSpec, body: str) -> str:
    return f"{spec.signature()}\n{textwrap.indent(body, '    ')}\n"


def extract_body(answer: str, name: str) -> str:
    """The body of the answer: a whole function or the body alone, fenced or not."""
    text = answer.strip()
    if "```" in text:
        text = text.split("```")[1]
        text = text.removeprefix("python").strip("\n")
    try:
        for node in ast.parse(text).body:
            if isinstance(node, ast.FunctionDef) and node.name == name:
                return "\n".join(ast.unparse(item) for item in node.body)
    except SyntaxError:
        pass
    body = textwrap.dedent(text).strip("\n")
    try:
        ast.parse("def probe():\n" + textwrap.indent(body, "    "))
    except SyntaxError:
        return _UNPARSED
    return body or _UNPARSED


def header(contract: ModelGenerationContract) -> str:
    """What every module of the run starts with: the contract's own import lines."""
    lines = "".join(f"{line}\n" for line in contract.imports)
    if contract.record_types():
        lines += f"{_ADAPTER}\n"
    return _HEADER + (f"{lines}\n\n" if lines else "")


def import_checks(contract: ModelGenerationContract) -> dict[str, tuple[str, str]]:
    """What runs before any model call: check id to the words that name it and its test."""
    checks: dict[str, tuple[str, str]] = {}
    for index, line in enumerate(contract.imports):
        checks[f"import_{index}"] = (
            f"{line!r} does not import",
            f"def test_import_{index}() -> None:\n    exec({line!r}, {{}})\n",
        )
    before = [*contract.imports, _ADAPTER]
    body = "".join(f"    {line}\n" for line in before)
    for index, name in enumerate(contract.record_types()):
        checks[f"record_{index}"] = (
            f"{name} is not a record type",
            f"def test_record_{index}(record_property) -> None:\n{body}"
            f"    record_property('fields', _describe({name}))\n",
        )
    seen: set[tuple[str, str]] = set()
    for check in contract.checks():
        for words, value in check.values():
            key = (value.type, value.canonical())
            if not record_name(value.type) or key in seen:
                continue
            seen.add(key)
            index = len(seen) - 1
            checks[f"value_{index}"] = (
                f"{check.id} {words} is not a {value.type}",
                f"def test_value_{index}() -> None:\n{body}    {value.literal()}\n",
            )
    return checks


def import_test_source(contract: ModelGenerationContract) -> str:
    """One test per import line, record type and record value, so each is named."""
    tests = [source for _, source in import_checks(contract).values()]
    return "\n\n".join([_DESCRIBE, *tests] if contract.record_types() else tests)


def stand_in(spec: ModelFunctionSpec) -> str:
    """A collaborator made from its signature and its own definition of done: a table, no model."""
    rows: list[str] = []
    for check in spec.done:
        values = {a.name: a.value.literal() for a in check.arguments}
        key = ", ".join(values[p.name] for p in spec.parameters)
        outcome = (
            f"raise {check.expected_error}('stand-in')"
            if check.expected is None
            else f"return {check.expected.literal()}"
        )
        rows.append(f"    if _args == repr([{key}]):\n        {outcome}")
    names = ", ".join(p.name for p in spec.parameters)
    shown = ", ".join(f"{p.name}={{{p.name}!r}}" for p in spec.parameters)
    body = "\n".join(
        [
            f"    _args = repr([{names}])",
            f"    if ({spec.name!r}, _args) not in _STATED:",
            f'        _UNSTATED.append(f"{spec.name}({shown})")',
            "        raise AssertionError(f'unstated call {_UNSTATED[-1]}')",
            *rows,
            f"    raise LookupError('no value for {spec.name}' + _args)",
        ]
    )
    return f"{spec.signature()}\n{body}\n"


def module_source(
    contract: ModelGenerationContract, bodies: Mapping[str, str], names: Sequence[str]
) -> str:
    specs = contract.functions()
    return header(contract) + "\n\n".join(
        function_source(specs[n], bodies[n]) for n in names if n in bodies
    )


def lone_module_source(
    contract: ModelGenerationContract, function: str, body: str
) -> str:
    """One function with the functions it calls replaced by stand-ins."""
    specs = contract.functions()
    others = [
        stand_in(specs[c])
        for c in specs[function].calls
        if c in specs and c != function
    ]
    log = _CALL_LOG if others else ""
    return (
        header(contract)
        + log
        + "\n\n".join([*others, function_source(specs[function], body)])
    )


def _stated(specs: Mapping[str, ModelFunctionSpec], call: ModelStatedCall) -> str:
    values = {a.name: a.value.literal() for a in call.arguments}
    key = ", ".join(values[p.name] for p in specs[call.function].parameters)
    return f"({call.function!r}, repr([{key}]))"


def one_test(
    check: ModelDoneCheck,
    module: str,
    specs: Mapping[str, ModelFunctionSpec] | None = None,
) -> str:
    """One check as a test; with ``specs`` the module holds stand-ins and the stated calls are enforced."""
    args = ", ".join(f"{a.name}={a.value.literal()}" for a in check.arguments)
    call = f"{module}.{check.function}({args})"
    if check.expected is None:
        body = [f"with pytest.raises({check.expected_error}):", f"    {call}"]
    else:
        want = check.expected.literal()
        shown = want
        if record_name(check.expected.type):
            shown = f"{check.expected.type} {check.expected.value!r}"
        body = [
            f"result = {call}",
            f"assert _same(result, {want}), (",
            f"    f'{check.function} returned {{result!r}} of type {{type(result).__name__}}, '",
            f"    'expected ' + {shown!r}",
            ")",
        ]
    if specs is not None and check.calls is not None:
        stated = ", ".join(_stated(specs, c) for c in check.calls)
        body = [
            f"{module}._STATED = [{stated}]",
            f"{module}._UNSTATED = []",
            "try:",
            *(f"    {line}" for line in body),
            "finally:",
            f"    assert not {module}._UNSTATED, (",
            f"        'unstated call ' + ', '.join({module}._UNSTATED)",
            "    )",
        ]
    return f"def test_{check.id}() -> None:\n" + "".join(f"    {x}\n" for x in body)


def level_test_source(
    contract: ModelGenerationContract,
    own: Sequence[ModelDoneCheck],
    joined: Sequence[ModelDoneCheck] = (),
    stand_ins: bool = False,
) -> str:
    """One level's test file; ``joined`` tests run against the joined present code."""
    imports = "import pytest\n\nimport module\n" + ("import joined\n" if joined else "")
    lines = [*contract.imports, *([_ADAPTER] if contract.record_types() else [])]
    imports += "".join(f"{line}\n" for line in lines)
    specs = contract.functions() if stand_ins else None
    tests = [one_test(c, "module", specs) for c in own]
    tests += [one_test(c, "joined") for c in joined]
    return imports + "\n\n" + "\n\n".join([_SAME, *tests])


def task_pieces(
    contract: ModelGenerationContract,
    function: str,
    bodies: Mapping[str, str],
    failing: ModelDoneCheck | None = None,
    error: str = "",
    failed_answers: Sequence[tuple[str, str]] = (),
    records: Sequence[str] = (),
) -> list[tuple[EnumContextFactor, str]]:
    """The pieces of a question that every run sends; the question is them joined by newlines."""
    specs = contract.functions()
    invariants = EnumContextFactor.INVARIANTS
    pieces = [(invariants, f"\nTask: {contract.task}")]
    if contract.imports:
        pieces.append(
            (
                EnumContextFactor.REPO_STATE,
                "\n".join(["The module starts with:", *contract.imports]),
            )
        )
    if records:
        pieces.append(
            (
                EnumContextFactor.CANONICAL_SHAPES,
                "\n".join(["The record types, with their fields:", *records]),
            )
        )
    pieces.append(
        (
            invariants,
            "\n".join(
                [
                    "All functions of the module (signature, then numbered requirements):",
                    *(f"{s.signature()}\n{s.rule()}" for s in specs.values()),
                ]
            ),
        )
    )
    pieces.append(
        (
            EnumContextFactor.REPO_STATE,
            "Present code of the module:\n"
            + module_source(contract, bodies, list(specs)),
        )
    )
    if failing is not None:
        pieces.append(
            (
                EnumContextFactor.LOCAL_FAILURES,
                "\n".join(
                    [
                        "This test fails. Its source:",
                        one_test(failing, "module"),
                        f"Its error: {error}",
                    ]
                ),
            )
        )
    for body, led_to in failed_answers:
        pieces.append(
            (
                EnumContextFactor.LOCAL_FAILURES,
                f"An answer that did not help:\n{body}\nIt led to: {led_to}",
            )
        )
    pieces.append(
        (
            invariants,
            f"Write the body of `{specs[function].signature()}` only. Reply with one python code block and nothing else.",
        )
    )
    return pieces


__all__ = [
    "EXEMPLAR",
    "EXEMPLAR_SOURCE",
    "extract_body",
    "function_source",
    "header",
    "import_checks",
    "import_test_source",
    "level_test_source",
    "lone_module_source",
    "module_source",
    "one_test",
    "stand_in",
    "task_pieces",
]
