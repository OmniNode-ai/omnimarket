# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the program writes from the contract: signatures, stand-ins, test files and prompts."""

from __future__ import annotations

import ast
import textwrap
from collections.abc import Mapping, Sequence

from omnimarket.models.function_generation import (
    ModelDoneCheck,
    ModelFunctionSpec,
    ModelGenerationContract,
)

_HEADER = "from __future__ import annotations\n\n"
# A stand-in raises this for an input no check of the called function holds: a gap of the contract, not of the code.
STAND_IN_MISSING = "no stand-in value for "
_UNPARSED = 'raise NotImplementedError("the answer did not parse")'

_EXEMPLAR = """Example of a correct answer for another function:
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
    return _HEADER + (f"{lines}\n\n" if lines else "")


def import_test_source(lines: Sequence[str]) -> str:
    """One test per import line, so a line that does not import is named before any model call."""
    return "\n\n".join(
        f"def test_import_{index}() -> None:\n    exec({line!r}, {{}})\n"
        for index, line in enumerate(lines)
    )


def stand_in(spec: ModelFunctionSpec) -> str:
    """A collaborator made from its signature and its own definition of done: a table, no model."""
    rows: list[str] = []
    for check in spec.done:
        values = {a.name: a.value.literal() for a in check.arguments}
        key = ", ".join(values.get(p.name, "None") for p in spec.parameters)
        outcome = (
            f"raise {check.expected_error}('stand-in')"
            if check.expected is None
            else f"return {check.expected.literal()}"
        )
        rows.append(f"    if _args == repr([{key}]):\n        {outcome}")
    names = ", ".join(p.name for p in spec.parameters)
    body = "\n".join(
        [
            f"    _args = repr([{names}])",
            *rows,
            f"    raise LookupError('{STAND_IN_MISSING}{spec.name}' + _args)",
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
    others = [stand_in(specs[c]) for c in specs[function].calls if c in specs]
    return header(contract) + "\n\n".join(
        [*others, function_source(specs[function], body)]
    )


def one_test(check: ModelDoneCheck, module: str) -> str:
    args = ", ".join(f"{a.name}={a.value.literal()}" for a in check.arguments)
    call = f"{module}.{check.function}({args})"
    head = f"def test_{check.id}() -> None:\n"
    if check.expected is None:
        return (
            f"{head}    with pytest.raises({check.expected_error}):\n        {call}\n"
        )
    want = check.expected.literal()
    return (
        f"{head}    result = {call}\n"
        f"    assert result == {want}, (\n"
        f"        f'{check.function} returned {{result!r}}, expected ' + {repr(want)!r}\n"
        f"    )\n"
        f"    assert type(result) is type({want})\n"
    )


def level_test_source(
    own: Sequence[ModelDoneCheck], joined: Sequence[ModelDoneCheck] = ()
) -> str:
    """One level's test file; ``joined`` tests run against the joined present code."""
    imports = "import pytest\n\nimport module\n" + ("import joined\n" if joined else "")
    tests = [one_test(c, "module") for c in own]
    tests += [one_test(c, "joined") for c in joined]
    return imports + "\n\n" + "\n\n".join(tests)


def task_prompt(
    contract: ModelGenerationContract,
    function: str,
    bodies: Mapping[str, str],
    failing: ModelDoneCheck | None = None,
    error: str = "",
    failed_answers: Sequence[tuple[str, str]] = (),
) -> str:
    specs = contract.functions()
    lines = [
        _EXEMPLAR,
        f"\nTask: {contract.task}",
        *(["The module starts with:", *contract.imports] if contract.imports else []),
        "All functions of the module (signature, then numbered requirements):",
        *(f"{s.signature()}\n{s.rule()}" for s in specs.values()),
        "Present code of the module:",
        module_source(contract, bodies, list(specs)),
    ]
    if failing is not None:
        lines += [
            "This test fails. Its source:",
            one_test(failing, "module"),
            f"Its error: {error}",
        ]
    for body, led_to in failed_answers:
        lines.append(f"An answer that did not help:\n{body}\nIt led to: {led_to}")
    lines.append(
        f"Write the body of `{specs[function].signature()}` only. Reply with one python code block and nothing else."
    )
    return "\n".join(lines)


__all__ = [
    "STAND_IN_MISSING",
    "extract_body",
    "function_source",
    "header",
    "import_test_source",
    "level_test_source",
    "lone_module_source",
    "module_source",
    "one_test",
    "stand_in",
    "task_prompt",
]
