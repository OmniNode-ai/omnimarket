# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the program writes from the contract: signatures, stand-ins, test files and prompts."""

from __future__ import annotations

import ast
import builtins
import textwrap
from collections.abc import Mapping, Sequence

from omnimarket.models.function_generation import (
    ModelDoneCheck,
    ModelFunctionSpec,
    ModelGenerationContract,
    ModelStatedCall,
    check_mark,
    record_name,
)
from omnimarket.nodes.node_function_generation_reducer.handlers.decisions import (
    restrictions,
    sent_code,
)

_BUILTIN_ERRORS = frozenset(
    n
    for n, v in vars(builtins).items()
    if isinstance(v, type) and issubclass(v, Exception)
)
_HEADER = "from __future__ import annotations\n\n"
_ADAPTER = "from pydantic import TypeAdapter as _TypeAdapter"
# What the stand-ins of a lone module share: the calls the running check states and the others seen.
_CALL_LOG = "_STATED: list = []\n_MADE: list = []\n_UNSTATED: list = []\n\n\n"
# Equal is not enough: every value and every value inside it has the expected type.
_SAME = """def _same(left, right):
    if type(left) is not type(right):
        return False
    if isinstance(left, (list, tuple)):
        return len(left) == len(right) and all(map(_same, left, right))
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same(left[k], right[k]) for k in left)
    if isinstance(left, (set, frozenset)):
        key = lambda item: (type(item).__name__, repr(item))
        return left == right and all(map(_same, sorted(left, key=key), sorted(right, key=key)))
    fields = getattr(type(left), "model_fields", None) or getattr(type(left), "__dataclass_fields__", None)
    if fields is not None:
        return all(_same(getattr(left, k), getattr(right, k)) for k in fields) and left == right
    return left == right"""
# Reads every closed list and record type reached from a type, from the type itself.
_DESCRIBE = """def _describe(root, required=True):
    import dataclasses
    import enum
    import typing

    import pydantic

    def show(kind):
        return kind.__name__ if isinstance(kind, type) else str(kind)

    def members(kind):
        if not isinstance(kind, type):
            return None
        if issubclass(kind, enum.Enum):
            return "enum", [f"{m.name}={m.value!r}" for m in kind], []
        if issubclass(kind, pydantic.BaseModel):
            word, fields = "model", {n: f.annotation for n, f in kind.model_fields.items()}
        elif issubclass(kind, tuple) and hasattr(kind, "_fields"):
            hints = typing.get_type_hints(kind)
            word, fields = "named tuple", {n: hints.get(n, object) for n in kind._fields}
        elif dataclasses.is_dataclass(kind):
            hints = typing.get_type_hints(kind)
            word, fields = "dataclass", {f.name: hints[f.name] for f in dataclasses.fields(kind)}
        elif typing.is_typeddict(kind):
            word, fields = "typed dict", typing.get_type_hints(kind)
        else:
            return None
        return word, [f"{n}: {show(a)}" for n, a in fields.items()], list(fields.values())

    lines, seen = [], set()

    def walk(kind):
        if isinstance(kind, (str, typing.ForwardRef)):
            raise TypeError(f"the type {kind!r} cannot be read")
        if isinstance(kind, list):
            for inner in kind:
                walk(inner)
            return
        origin = typing.get_origin(kind)
        if origin is typing.Literal:
            return
        args = typing.get_args(kind)
        if origin is typing.Annotated:
            args = args[:1]
        for inner in args:
            walk(inner)
        found = None if kind in seen else members(kind)
        if found is None:
            return
        seen.add(kind)
        word, items, inner_types = found
        lines.append(kind.__name__ + " (" + word + "): " + ", ".join(items))
        for inner in inner_types:
            walk(inner)

    if members(root) is None:
        if required:
            raise TypeError(f"{root!r} is no pydantic model, named tuple or enum")
        return ""
    walk(root)
    return "\\n".join(lines)"""
# The one key of a stated call, for the call the test states and the call the stand-in sees: a set
# has one order wherever it sits, in a container or a record.
_KEY = """def _key(value):
    if isinstance(value, (set, frozenset)):
        return "frozenset(" + ", ".join(sorted(map(_key, value))) + ")"
    if isinstance(value, dict):
        return "{" + ", ".join(sorted(_key(k) + ": " + _key(v) for k, v in value.items())) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(map(_key, value)) + "]"
    if isinstance(value, tuple):
        return type(value).__name__ + "(" + ", ".join(map(_key, value)) + ")"
    fields = getattr(type(value), "model_fields", None) or getattr(type(value), "__dataclass_fields__", None)
    if fields is not None:
        shown = ", ".join(k + "=" + _key(getattr(value, k)) for k in fields)
        return type(value).__name__ + "(" + shown + ")"
    return repr(value)


"""
_UNPARSED = 'raise NotImplementedError("the answer did not parse")'

_EXEMPLAR = """Example of a correct answer for another function:
signature: def clamp_low(value: int, floor: int) -> int:
rule: 1. Return value, or floor when value is under floor.
answer:
```python
return max(value, floor)
```"""


# Written into a level's test file: records the calls the checked function makes and judges each one against
# its own contract, deepest first. Without a value in its checks a call of the right type stays unjudged.
_TRACE = """def _judged(name, seen):
    args, result, error, held, typed = seen
    for values, matches in held:
        if values == args:
            return "ok" if matches(result, error) else "fails"
    if error is not None:
        # A declared error for inputs no check holds shows no violation: the input may be the fault.
        if isinstance(error, (ImportError, OSError)) or type(error) in typed.refusals:
            return "unknown"
        return "fails"
    return "unknown" if typed(result) else "fails"


def _gather(calls, depth, parent):
    helpers = []
    callers = []
    unknowns = []
    for name, seen, inner in calls:
        verdict = _judged(name, seen)
        if verdict == "ok":
            continue
        args, result, error, held, typed = seen
        misused = False
        for k, v in args:
            if k in typed.types:
                try:
                    _TypeAdapter(typed.types[k]).validate_python(v, strict=True)
                except ValueError:
                    misused = True
                    break
        if misused:
            callers.append((depth - 1, parent or "", ("caller", parent or "", depth - 1, "", ())))
            continue
        child_helpers, child_callers, child_unknowns = _gather(inner, depth + 1, name)
        helpers.extend(child_helpers)
        callers.extend(child_callers)
        unknowns.extend(child_unknowns)
        if child_helpers:
            continue
        if verdict == "fails":
            got = f"raised {error!r}" if error is not None else f"returned {result!r}"
            shown = ", ".join(f"{k}={v!r}" for k, v in args)
            order = list(_SPECS).index(name) if name in _SPECS else 0
            helpers.append((depth, order, ("helper", name, depth, f"{name}({shown}) {got}", args)))
        elif verdict == "unknown":
            shown = ", ".join(f"{k}={v!r}" for k, v in args)
            unknowns.append(("unassigned", name, depth, f"no value in the checks of {name} judges this call: " + shown, ()))
    return helpers, callers, unknowns


def _blame(calls, depth=1, parent=None):
    helpers, callers, unknowns = _gather(calls, depth, parent)
    if helpers:
        helpers.sort(key=lambda item: (-item[0], item[1]))
        return helpers[0][2]
    if callers:
        callers.sort(key=lambda item: -item[0])
        return callers[0][2]
    if unknowns:
        return unknowns[0]
    return None


def _traced(module, root, specs, record_property, call):
    import copy, inspect, json

    stack = [[]]
    originals = {name: getattr(module, name) for name in specs if hasattr(module, name)}

    def wrap(name, function):
        def traced(*args, **kwargs):
            bound = inspect.signature(function).bind(*args, **kwargs)
            given = tuple((k, copy.deepcopy(v)) for k, v in bound.arguments.items())
            stack.append([])
            result, error = None, None
            try:
                result = function(*args, **kwargs)
                return result
            except Exception as exc:
                error = exc
                raise
            finally:
                inner = stack.pop()
                if name != root:
                    held, typed = specs[name]
                    stack[-1].append((name, (given, result, error, held, typed), inner))
                else:
                    stack[-1].extend(inner)

        return traced

    for name, function in originals.items():
        setattr(module, name, wrap(name, function))
    failure = None
    try:
        call()
    except BaseException as exc:
        failure = exc
        raise
    finally:
        for name, function in originals.items():
            setattr(module, name, function)
        found = _blame(stack[0])
        if found is None and isinstance(failure, (ImportError, OSError)):
            found = ("unassigned", root, 0, f"a dependency is missing: {failure!r}", ())
        if found is None:
            found = ("caller", root, 0, "", ())
        kind, name, depth, why, args = found
        name = name or root
        sent = {}
        for key, value in args:
            sent[key] = _TypeAdapter(specs[name][1].types[key]).dump_json(value).decode()
        record_property("blame", json.dumps([kind, name, depth, why, sent]))"""


def _traced_specs(contract: ModelGenerationContract) -> str:
    """Each function's valued checks and result type, as the source of the trace's table."""
    rows = []
    for spec in contract.functions().values():
        held = []
        for check in spec.done:
            values = {a.name: a.value.literal() for a in check.arguments}
            args = "".join(f"({p.name!r}, {values[p.name]}), " for p in spec.parameters)
            if check.expected is None:
                matches = f"lambda r, e: type(e) is {check.expected_error}"
            else:
                matches = (
                    f"lambda r, e: e is None and _same(r, {check.expected.literal()})"
                )
            held.append(f"(({args}), {matches})")
        types = ", ".join(f"{p.name!r}: {p.type}" for p in spec.parameters)
        declared = (*(c.expected_error for c in spec.done), *spec.errors)
        refused = "".join(
            f"{name}, " for name in dict.fromkeys(declared) if name in _BUILTIN_ERRORS
        )
        rows.append(
            f"    {spec.name!r}: ([{', '.join(held)}], "
            f"_typed({spec.result}, {{{types}}}, ({refused}))),"
        )
    return "_SPECS = {\n" + "\n".join(rows) + "\n}"


_TYPED = """def _typed(result_type, types, refusals):
    def check(value):
        try:
            _TypeAdapter(result_type).validate_python(value, strict=True)
        except ValueError:
            return False
        return True

    check.types = types
    check.refusals = refusals
    return check"""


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
        # Written again from its syntax tree, as a whole function is: no comment stays.
        kept = "\n".join(ast.unparse(item) for item in ast.parse(body).body)
    except SyntaxError:
        return _UNPARSED
    return kept or _UNPARSED


def header(contract: ModelGenerationContract) -> str:
    """What every module of the run starts with: the contract's own import lines."""
    lines = "".join(f"{line}\n" for line in contract.imports)
    if contract.record_types():
        lines += f"{_ADAPTER}\n"
    if contract.uses_datetime() and "datetime" not in contract.imported_names():
        lines += "from datetime import datetime\n"
    return _HEADER + (f"{lines}\n\n" if lines else "")


def _imported_modules(contract: ModelGenerationContract) -> list[str]:
    """Every module an import line reads from."""
    found: list[str] = []
    for line in contract.imports:
        for node in ast.parse(line).body:
            if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                found.append(node.module)
            elif isinstance(node, ast.Import):
                found.extend(alias.name for alias in node.names)
    return list(dict.fromkeys(found))


def import_checks(contract: ModelGenerationContract) -> dict[str, tuple[str, str]]:
    """What runs before any model call: check id to the words that name it and its test."""
    checks: dict[str, tuple[str, str]] = {}
    for index, line in enumerate(contract.imports):
        checks[f"import_{index}"] = (
            f"{line!r} does not import",
            f"def test_import_{index}() -> None:\n    exec({line!r}, {{}})\n",
        )
    before = [*contract.imports, _ADAPTER]
    if contract.uses_datetime() and "datetime" not in contract.imported_names():
        before.append("from datetime import datetime")
    body = "".join(f"    {line}\n" for line in before)
    for index, name in enumerate(contract.record_types()):
        checks[f"record_{index}"] = (
            f"{name} is not a record type",
            f"def test_record_{index}(record_property) -> None:\n{body}"
            f"    record_property('fields', _describe({name}))\n",
        )
    named = sorted(
        n
        for n in contract.imported_names() - set(contract.record_types())
        if "." not in n
    )
    for index, name in enumerate(named):
        checks[f"imported_{index}"] = (
            f"{name} cannot be read as a type",
            f"def test_imported_{index}(record_property) -> None:\n{body}"
            f"    record_property('fields', _describe({name}, False))\n",
        )
    for index, module in enumerate(_imported_modules(contract)):
        checks[f"lists_{index}"] = (
            f"the closed lists of {module} cannot be read",
            f"def test_lists_{index}(record_property) -> None:\n"
            "    import enum\n    import importlib\n\n"
            f"    found = vars(importlib.import_module({module!r})).values()\n"
            "    names = [\n"
            "        kind.__name__\n"
            "        for kind in found\n"
            "        if isinstance(kind, type) and issubclass(kind, enum.Enum) and list(kind)\n"
            "    ]\n"
            "    record_property('fields', '\\n'.join(f'closed-list: {n}' for n in sorted(names)))\n",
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
    described = any("_describe(" in test for test in tests)
    return "\n\n".join([_DESCRIBE, *tests] if described else tests)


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
        rows.append(f"    if _args == _key([{key}]):\n        {outcome}")
    names = ", ".join(p.name for p in spec.parameters)
    shown = ", ".join(f"{p.name}={{{p.name}!r}}" for p in spec.parameters)
    body = "\n".join(
        [
            f"    _args = _key([{names}])",
            f"    if ({spec.name!r}, _args) not in _STATED:",
            f'        _UNSTATED.append(f"{spec.name}({shown})")',
            "        raise AssertionError(f'unstated call {_UNSTATED[-1]}')",
            f"    _MADE.append(({spec.name!r}, _args))",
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
    log = _CALL_LOG + _KEY if others else ""
    return (
        header(contract)
        + log
        + "\n\n".join([*others, function_source(specs[function], body)])
    )


def type_source(contract: ModelGenerationContract, bodies: Mapping[str, str]) -> str:
    """The module the type check reads: every function, a typed stand-in where no body is given."""
    specs = contract.functions()
    return header(contract) + "\n\n".join(
        function_source(specs[n], bodies.get(n, "raise NotImplementedError"))
        for n in specs
    )


def _stated(specs: Mapping[str, ModelFunctionSpec], call: ModelStatedCall) -> str:
    values = {a.name: a.value.literal() for a in call.arguments}
    key = ", ".join(values[p.name] for p in specs[call.function].parameters)
    return f"({call.function!r}, _key([{key}]))"


def one_test(
    check: ModelDoneCheck,
    module: str,
    specs: Mapping[str, ModelFunctionSpec] | None = None,
    traced: bool = False,
) -> str:
    """One check as a test; with ``specs`` the module holds stand-ins and the stated calls are enforced."""
    args = ", ".join(f"{a.name}={a.value.literal()}" for a in check.arguments)
    call = f"{module}.{check.function}({args})"
    mark = check_mark(check.id)
    if check.returns_type is not None:
        missed = f"{mark} {check.function} did not return a {check.returns_type}"
        body = [
            "try:",
            f"    result = {call}",
            f"    _TypeAdapter({check.returns_type}).validate_python(result, strict=True)",
            "except Exception as exc:",
            f"    raise AssertionError({missed!r} + f': {{exc!r}}')",
        ]
    elif check.expected is None:
        missed = f"{mark} {check.function} did not raise {check.expected_error}"
        body = [
            "try:",
            f"    {call}",
            f"except {check.expected_error}:",
            "    pass",
            "else:",
            f"    raise AssertionError({missed!r})",
        ]
    else:
        want = check.expected.literal()
        shown = want
        if record_name(check.expected.type):
            shown = f"{check.expected.type} {check.expected.value!r}"
        body = [
            f"result = {call}",
            f"assert _same(result, {want}), (",
            f"    f'{mark} {check.function} returned {{result!r}} of type {{type(result).__name__}}, '",
            f"    'expected ' + {shown!r}",
            ")",
        ]
    if specs is not None and check.calls is not None:
        ways = [
            "[" + ", ".join(_stated(specs, c) for c in way) + "]"
            for way in check.call_ways()
        ]
        union = ", ".join(_stated(specs, c) for c in check.stated_calls())
        if "_key(" in union:
            union = union.replace("_key(", f"{module}._key(")
            ways = [w.replace("_key(", f"{module}._key(") for w in ways]
        body = [
            f"{module}._STATED = [{union}]",
            f"{module}._MADE = []",
            f"{module}._UNSTATED = []",
            "try:",
            *(f"    {line}" for line in body),
            "finally:",
            f"    assert not {module}._UNSTATED, (",
            f"        '{mark} unstated call ' + ', '.join({module}._UNSTATED)",
            "    )",
            f"ways = [{', '.join(ways)}]",
            f"assert sorted({module}._MADE) in [sorted(way) for way in ways], (",
            f"    f'{mark} the calls differ from the stated ones: made {{{module}._MADE}}, '",
            "    f'stated one of {ways}'",
            ")",
        ]
    if traced:
        inner = "".join(f"        {x}\n" for x in body)
        return (
            f"def test_{check.id}(record_property) -> None:\n"
            f"    def _call():\n{inner}"
            f"    _traced({module}, {check.function!r}, _SPECS, record_property, _call)\n"
        )
    return f"def test_{check.id}() -> None:\n" + "".join(f"    {x}\n" for x in body)


def level_test_source(
    contract: ModelGenerationContract,
    own: Sequence[ModelDoneCheck],
    joined: Sequence[ModelDoneCheck] = (),
    stand_ins: bool = False,
) -> str:
    """One level's test file; ``joined`` tests run against the joined present code."""
    imports = "import pytest\n\nimport module\n" + ("import joined\n" if joined else "")
    traced = not stand_ins and not joined
    adapter = (
        traced
        or contract.record_types()
        or any(c.returns_type for c in (*own, *joined))
    )
    lines = [*contract.imports, *([_ADAPTER] if adapter else [])]
    if contract.uses_datetime() and "datetime" not in contract.imported_names():
        lines.append("from datetime import datetime")
    imports += "".join(f"{line}\n" for line in lines)
    specs = contract.functions() if stand_ins else None
    tests = [one_test(c, "module", specs, traced) for c in own]
    tests += [one_test(c, "joined") for c in joined]
    head = [_SAME]
    if traced:
        head += [_TYPED, _traced_specs(contract), _TRACE]
    return imports + "\n\n" + "\n\n".join([*head, *tests])


def extract_bodies(answer: str, names: Sequence[str]) -> dict[str, str]:
    """The body of each named function of one answer; a name it does not define is left out."""
    text = answer.strip()
    if "```" in text:
        text = text.split("```")[1].removeprefix("python").strip("\n")
    try:
        nodes = ast.parse(text).body
    except SyntaxError:
        return {}
    return {
        node.name: "\n".join(ast.unparse(item) for item in node.body)
        for node in nodes
        if isinstance(node, ast.FunctionDef) and node.name in names
    }


def _contract_text(contract: ModelGenerationContract) -> str:
    """Every text the contract holds: what a string literal of shown code may repeat."""
    found: list[str] = []
    queue: list[object] = [contract.model_dump()]
    while queue:
        item = queue.pop()
        if isinstance(item, str):
            found.append(item)
        elif isinstance(item, dict):
            queue.extend(item.values())
        elif isinstance(item, list | tuple):
            queue.extend(item)
    return "\n".join(found)


def _present_code(contract: ModelGenerationContract, bodies: Mapping[str, str]) -> str:
    """The present code, without anything a check's error could have written into it."""
    known = _contract_text(contract)
    shown = {name: sent_code(body, known) for name, body in bodies.items()}
    names = list(contract.functions())
    return module_source(contract, {n: b for n, b in shown.items() if b}, names)


def _announced(specs: Mapping[str, ModelFunctionSpec], name: str) -> list[str]:
    """What the judge refuses in this function, from the judge's own list."""
    said = restrictions(name, specs[name].calls, list(specs))
    return [f"A body of {name} with one of these is refused without a test:", *said]


def whole_prompt(
    contract: ModelGenerationContract,
    names: Sequence[str],
    bodies: Mapping[str, str],
    failing: str,
    records: Sequence[str] = (),
) -> str:
    specs = contract.functions()
    lines = [
        _EXEMPLAR,
        f"\nTask: {contract.task}",
        *(["The module starts with:", *contract.imports] if contract.imports else []),
        *(
            [
                "The record types and closed lists, with their fields and members:",
                *records,
            ]
            if records
            else []
        ),
        "All functions of the module (signature, then numbered requirements):",
        *(f"{s.signature()}\n{s.rule()}" for s in specs.values()),
        "Present code of the module:",
        _present_code(contract, bodies),
        *(line for name in names for line in _announced(specs, name)),
        f"Repairs of single functions went back and forth. The failing checks: {failing}",
        f"Write every function of this list again, together: {', '.join(names)}. "
        "Reply with one python code block holding these functions and nothing else.",
    ]
    return "\n".join(lines)


def task_prompt(
    contract: ModelGenerationContract,
    function: str,
    bodies: Mapping[str, str],
    failing: ModelDoneCheck | None = None,
    error: str = "",
    failed_answers: Sequence[tuple[str, str]] = (),
    records: Sequence[str] = (),
    type_error: str = "",
) -> str:
    specs = contract.functions()
    lines = [
        _EXEMPLAR,
        f"\nTask: {contract.task}",
        *(["The module starts with:", *contract.imports] if contract.imports else []),
        *(
            [
                "The record types and closed lists, with their fields and members:",
                *records,
            ]
            if records
            else []
        ),
        "All functions of the module (signature, then numbered requirements):",
        *(f"{s.signature()}\n{s.rule()}" for s in specs.values()),
        "Present code of the module:",
        _present_code(contract, bodies),
        *_announced(specs, function),
    ]
    if type_error:
        lines += [
            "The strict type check (mypy --strict) refuses this function.",
            f"Its error: {type_error}",
        ]
    if failing is not None:
        # The test as it is run: the function's own against stand-ins, a sent-down one joined.
        own = failing in specs[function].done
        lines += [
            "This test fails. Its source:",
            one_test(failing, "module", specs) if own else one_test(failing, "joined"),
            f"Its error: {error}",
        ]
    for body, led_to in failed_answers:
        if shown := sent_code(body, _contract_text(contract)):
            lines.append(f"An answer that did not help:\n{shown}\nIt led to: {led_to}")
    lines.append(
        f"Write the whole function `{specs[function].signature()}`, its def line at the left margin. Reply with one python code block and nothing else."
    )
    return "\n".join(lines)


__all__ = [
    "extract_bodies",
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
    "task_prompt",
    "type_source",
    "whole_prompt",
]
