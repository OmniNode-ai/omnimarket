# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerFunctionGenerationReducer: the pure rule of one generation run (OMN-28423).

Definition-B: ``handle`` takes a state and message, or a bus message whose row the runtime bound. No clock,
file or network.
Exemplar: ``node_code_eval_trial_reducer`` (stored state and one message give the next state and the emissions).

The same rule serves every level (the level is a field of a gate):

0. no model is asked before every function check of every part failed at its own assertion on a planted
   wrong version, and every closed list a rule names is one the question shows;
1. a part's functions are asked of a model all at once, each alone;
2. an answer is judged alone, its callees replaced by stand-ins; it joins only after it passed;
3. every function ready: the part is tested; every part passed: the workflow is tested;
4. a verdict is kept when more required tests pass, or as many with the asked test among them in a set not yet seen;
5. one failing test is asked about again, the least asked first; a fault found above the function level is first
   sent down as a new function test that fails on the present code;
6. tries without progress reaching the stored limit close the run as stuck;
7. a call that ended without an answer, or whose answer was refused, is no try: it is asked again until the
   stored limit of such calls, then the run closes as unserved;
8. every call has the stored time from the moment it left the loop: a tick that finds it past that, and a reply
   that arrives past it, end it as a call without an answer. The reducer reads no clock: the send time and
   the arrival time come with their events (OMN-28637). A call with no send time, stored before that or with
   its receipt still on the way, has the stored time from the first tick that saw it;
9. a test command nobody answered is asked again and uses up no such call, until the stored longest test
   wait, counted from its first asking, is over: then the run closes as unserved. Calls found past their
   time in one step are taken together: an ending one first, by the smallest key, and nothing is sent;
   else each is asked again in the order of its key (OMN-28727).

The reducer keeps one stored row per run: a bus message is applied to it by the rule above, the next
row is staged, and the returned state event names what to send; the runtime writes both together, so a
restart loses neither. A second row lists the open runs: a runtime tick names no run, so it is folded
into that row, which answers with one check-due event per open run.

The list is a shortcut and the stored run state the authority. Each tick also asks for one page of the stored
runs after the position that row keeps, and an open run the page holds and the list does not is listed again
(OMN-28637). A run id names one run with one contract: an admission that finds another under its key is
refused by name.
"""

from __future__ import annotations

import ast
import builtins
import hashlib
import json
import re
import textwrap
from collections import deque
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import NamedTuple
from uuid import UUID

from omnibase_core.models.delegation.wire.model_delegation_result import (
    ModelDelegationResult,
)
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick
from omnibase_infra.runtime.state_io.state_store_adapter import (
    CONTEXTVAR_STATE_IO_ROWS,
)
from pydantic import ValidationError

from omnimarket.handlers.python_names import unbound_names
from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.function_generation import (
    OPEN_RUNS_KEY,
    STATE_VERSION,
    TYPE_CHECK,
    EnumCheckFailure,
    EnumGateStatus,
    EnumGenerationLevel,
    EnumRunOutcome,
    EnumRunPhase,
    ModelCheckResult,
    ModelDoneCheck,
    ModelFunctionSpec,
    ModelGateState,
    ModelGenerationAnswered,
    ModelGenerationCallSent,
    ModelGenerationCheckDue,
    ModelGenerationContract,
    ModelGenerationEarlierRunDue,
    ModelGenerationEarlierRunFound,
    ModelGenerationEnded,
    ModelGenerationOpenRunsFound,
    ModelGenerationPageDue,
    ModelGenerationReduceInput,
    ModelGenerationReduceOutput,
    ModelGenerationReplyArrived,
    ModelGenerationRow,
    ModelGenerationRunAdmitted,
    ModelGenerationRunRequest,
    ModelGenerationState,
    ModelGenerationStateReduced,
    ModelGenerationTaskRequested,
    ModelGenerationTick,
    ModelGenerationUnanswered,
    ModelGenerationVerdict,
    ModelLevelSpec,
    ModelRequirement,
    ModelStatedCall,
    ModelTestRunCompleted,
    ModelTestRunRequest,
    ModelTypeIdentity,
    call_id,
    check_mark,
    job_key_of,
    record_name,
    sources_digest,
)
from omnimarket.models.function_generation.model_messages import (
    EnumWholeAttempt,
    ModelCheckRow,
    ModelFailedAnswer,
    ModelPendingCall,
    ModelRepairOrigin,
    ModelRepairRecord,
    ModelRequestIds,
)
from omnimarket.models.overlay_documents.model_function_generation_overlay import (
    ModelFunctionGenerationOverlay,
)
from omnimarket.nodes.node_function_generation_reducer.models import (
    GenerationCheckDue,
    GenerationEarlierRunDue,
    GenerationPageDue,
    GenerationStateReduced,
)

# --- moved from decisions.py ---


def keeps_answer(
    before: frozenset[str],
    after: frozenset[str],
    asked: str | None,
    seen: frozenset[frozenset[str]],
) -> bool:
    """Progress: more tests pass, or as many with the asked one among them in a set not seen before."""
    if len(after) > len(before):
        return True
    if len(after) == len(before) and asked in after and after not in seen:
        return True
    return False


def choose_failing_test(failing: Sequence[str], asked: Mapping[str, int]) -> str:
    """The failing test asked about least often, by name when equal."""
    return min(failing, key=lambda test_id: (asked.get(test_id, 0), test_id))


def proven_by(
    passed: frozenset[str], wrong_failures: Mapping[str, str]
) -> frozenset[str]:
    """Checks a correct body passed and a wrong body failed at their own assertion."""
    return frozenset(
        check_id for check_id in passed if wrong_failures.get(check_id) == "assertion"
    )


def reaching(target: str, calls: Mapping[str, Collection[str]]) -> frozenset[str]:
    """The target and every function that reaches it, directly or through others."""
    callers: dict[str, list[str]] = {}
    for caller, callees in calls.items():
        for callee in callees:
            callers.setdefault(callee, []).append(caller)
    visited = {target}
    queue = deque([target])
    while queue:
        for caller in callers.get(queue.popleft(), []):
            if caller not in visited:
                visited.add(caller)
                queue.append(caller)
    return frozenset(visited)


def waits_for(calls: Mapping[str, Collection[str]]) -> dict[str, frozenset[str]]:
    """For each item, the items it calls, directly or through others, that do not call it back.

    Those must hold before it is joined; items of one cycle wait for none of their own cycle.
    """
    reached_by = {item: reaching(item, calls) for item in calls}
    return {
        item: frozenset(
            other
            for other in calls
            if item in reached_by[other] and other not in reached_by[item]
        )
        for item in calls
    }


def ran_out(since: datetime, at: datetime, limit_seconds: int) -> bool:
    """Whether a call that started at ``since`` has no time left at ``at``."""
    return (at - since).total_seconds() >= limit_seconds


def counts_from(call: ModelPendingCall) -> datetime | None:
    """The one time a call's limit counts from: its sending, else when the loop asked for it.

    The receipt of the sending may be on its way or lost. The asking is known from the message that
    made the call and is never after the sending, so no late reply passes and no lost receipt lengthens
    the wait. A run stored without either counts from the first tick that saw the call.
    """
    return call.sent_at or call.asked_at or call.waiting_since


def choose_blame(
    blames: Mapping[str, tuple[str, int, int]], asked: Mapping[str, int]
) -> str:
    """The failing check to act on: helper before caller, deepest first, then the contract's order."""
    rank = {"helper": 0, "caller": 1}
    assignable = [check for check, blame in blames.items() if blame[0] in rank]
    if not assignable:
        return ""
    return min(
        assignable,
        key=lambda c: (
            rank[blames[c][0]],
            -blames[c][1],
            asked.get(c, 0),
            blames[c][2],
            c,
        ),
    )


def carried_bodies(
    earlier: ModelGenerationState,
    current: ModelGenerationContract,
) -> dict[str, str]:
    """Select ready bodies under the same name and signature for fresh validation."""
    earlier_functions = earlier.contract.functions()
    result: dict[str, str] = {}
    for name, spec in current.functions().items():
        if name not in earlier.ready:
            continue
        body = earlier.bodies.get(name)
        if not body:
            continue
        earlier_spec = earlier_functions.get(name)
        if earlier_spec is None:
            continue
        if earlier_spec.signature() != spec.signature():
            continue
        result[name] = body
    return result


def missing_type_imports(
    results: tuple[ModelCheckResult, ...],
    permitted: dict[str, tuple[str, ...]],
    unbound: set[str],
    retried: bool,
) -> tuple[str, ...]:
    """Return sorted unique imports only for a first failure due solely to missing declared types."""
    if retried:
        return ()

    failed = [result for result in results if not result.passed]
    if not failed:
        return ()

    mypy_pattern = re.compile(
        r'^artifact\.py:\d+(?::\d+)?:\s+error:\s+Name\s+"([^"]+)"\s+is\s+not\s+defined\s+\[name-defined\]\s*$'
    )
    name_error_pattern = re.compile(
        r"^NameError:\s+name\s+(['\"])([^'\"]+)\1\s+is\s+not\s+defined$"
    )

    imports: set[str] = set()

    for result in failed:
        error = result.error
        if not isinstance(error, str) or not error:
            return ()

        if result.check_id == TYPE_CHECK:
            lines = error.splitlines()
            if not lines:
                return ()
            names: list[str] = []
            for line in lines:
                match = mypy_pattern.match(line)
                if match is None:
                    return ()
                names.append(match.group(1))
            if not names:
                return ()
        else:
            if result.failure != EnumCheckFailure.ERROR:
                return ()
            first_line = error.splitlines()[0] if error.splitlines() else ""
            match = name_error_pattern.match(first_line)
            if match is None:
                return ()
            names = [match.group(2)]

        for name in names:
            if name not in unbound:
                return ()
            modules = permitted.get(name)
            if modules is None or len(modules) != 1:
                return ()
            imports.add(f"from {modules[0]} import {name}")

    return tuple(sorted(imports))


def oscillates(history: Sequence[str]) -> bool:
    """True only when the last three entries are A, B, A, with A not ending in '#'."""
    if len(history) < 3:
        return False
    third_last, middle, last = history[-3], history[-2], history[-1]
    return last == third_last and last != middle and not last.endswith("#")


FORBIDDEN_STATEMENTS: tuple[tuple[type[ast.stmt], str], ...] = (
    (ast.Import, "Import statements are forbidden."),
    (ast.ImportFrom, "From-import statements are forbidden."),
    (ast.Global, "Global statements are forbidden."),
    (ast.Nonlocal, "Nonlocal statements are forbidden."),
)


def _call_refusal(name: str) -> str:
    return f"Calls to {name} are forbidden."


def refused_calls(
    function: str, allowed: Collection[str], others: Collection[str]
) -> tuple[str, ...]:
    """The module's functions this one may not call."""
    return tuple(n for n in others if n not in allowed and n != function)


def restrictions(
    function: str, allowed: Collection[str], others: Collection[str]
) -> tuple[str, ...]:
    """Every sentence the judge can refuse a body of this function with."""
    return (
        *(sentence for _, sentence in FORBIDDEN_STATEMENTS),
        *(_call_refusal(n) for n in refused_calls(function, allowed, others)),
    )


def forbidden_construct(
    body: str, function: str, allowed: Collection[str], others: Collection[str]
) -> str:
    """Return "" when the body is allowed, else a short sentence naming the construct."""
    try:
        tree = ast.parse("def probe():\n" + textwrap.indent(body, "    "))
    except SyntaxError:
        return ""
    for node in ast.walk(tree):
        for kind, sentence in FORBIDDEN_STATEMENTS:
            if isinstance(node, kind):
                return sentence
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in refused_calls(function, allowed, others)
        ):
            return _call_refusal(node.func.id)
    return ""


def sent_code(body: str, known: str) -> str:
    """A function body as it may be shown in a question: nothing a check wrote into it."""
    try:
        tree = ast.parse("def probe():\n" + textwrap.indent(body, "    "))
    except SyntaxError:
        return ""
    func = tree.body[0]
    assert isinstance(func, ast.FunctionDef)

    def visit(node: ast.AST) -> None:
        for field, value in ast.iter_fields(node):
            if isinstance(value, list):
                if value and all(isinstance(item, ast.stmt) for item in value):
                    setattr(node, field, process(value) or [ast.Pass()])
                else:
                    for item in value:
                        if isinstance(item, ast.AST):
                            visit(item)
            elif isinstance(value, ast.AST):
                visit(value)

    def process(stmts: list[ast.stmt]) -> list[ast.stmt]:
        kept = [
            stmt
            for stmt in stmts
            if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant))
        ]
        for stmt in kept:
            visit(stmt)
        return kept

    func.body = process(func.body)
    if not func.body:
        return ""
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bytes):
                node.value = b""
            elif (
                isinstance(node.value, str)
                and len(node.value) > 2  # too short to carry an error
                and node.value not in known
            ):
                node.value = ""
    return "\n".join(ast.unparse(stmt) for stmt in func.body)


# --- moved from render.py ---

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
        if required:
            lines.append(f"defined-in: {kind.__name__} {kind.__module__}")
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
    # A failed case records what it had live before any message text is written; the
    # raised failure re-raises bare, so the assertion's own file:line stays last.
    expected = "None"
    if check.expected_error is not None:
        expected = repr({"type": "exception", "value": check.expected_error})
    elif check.returns_type is not None:
        expected = repr({"type": "type", "value": check.returns_type})
    elif check.expected is not None:
        expected = f"_seen({check.expected.literal()})"
    record = [
        "import json",
        "def _seen(value):",
        '    return {"type": type(value).__name__, "value": repr(value)}',
        "def _observed(received, error_class):",
        '    record_property("observation", json.dumps({',
        f"        'case': {check.id!r},",
        "        'arguments': [",
        *(
            f"            {{'name': {a.name!r}, **_seen({a.value.literal()})}},"
            for a in check.arguments
        ),
        "        ],",
        f"        'expected': {expected},",
        "        'received': received,",
        "        'error_class': error_class}))",
    ]
    if check.returns_type is not None:
        missed = f"{mark} {check.function} did not return a {check.returns_type}"
        body = [
            *record,
            "try:",
            f"    result = {call}",
            "except Exception as exc:",
            "    _observed(None, type(exc).__name__)",
            "    raise",
            "try:",
            f"    _TypeAdapter({check.returns_type}).validate_python(result, strict=True)",
            "except Exception as exc:",
            "    _observed(_seen(result), 'AssertionError')",
            f"    raise AssertionError({missed!r} + f': {{exc!r}}')",
        ]
    elif check.expected is None:
        missed = f"{mark} {check.function} did not raise {check.expected_error}"
        body = [
            *record,
            "try:",
            f"    result = {call}",
            f"except {check.expected_error}:",
            "    pass",
            "except Exception as exc:",
            "    _observed(None, type(exc).__name__)",
            "    raise",
            "else:",
            "    _observed(_seen(result), 'AssertionError')",
            f"    raise AssertionError({missed!r})",
        ]
    else:
        want = check.expected.literal()
        shown = want
        if record_name(check.expected.type):
            shown = f"{check.expected.type} {check.expected.value!r}"
        body = [
            *record,
            "try:",
            f"    result = {call}",
            "except Exception as exc:",
            "    _observed(None, type(exc).__name__)",
            "    raise",
            f"if not _same(result, {want}):",
            "    _observed(_seen(result), 'AssertionError')",
            "    raise AssertionError(",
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
    return f"def test_{check.id}(record_property) -> None:\n" + "".join(
        f"    {x}\n" for x in body
    )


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


def linked_requirements(
    contract: ModelGenerationContract, check: ModelDoneCheck
) -> tuple[str, tuple[ModelRequirement, ...]]:
    """Whose check this is and the requirements it names, in their declared order.

    A check the loop wrote itself is in no definition of done: it has no linked requirement, and
    the number it was built with is not read as one.
    """
    owners: list[tuple[str, ModelLevelSpec]] = [
        *((f"function `{s.name}`", s) for s in contract.functions().values()),
        *(
            (f"part `{p.name}`, calling function `{check.function}`", p.level)
            for p in contract.parts
        ),
        (f"the workflow, calling function `{check.function}`", contract.workflow),
        (f"the runtime checks, calling function `{check.function}`", contract.runtime),
    ]
    for owner, spec in owners:
        if check in spec.done:
            named = set(check.requirements)
            return owner, tuple(r for r in spec.requirements if r.number in named)
    return f"function `{check.function}`", ()


def _named_check(
    check_id: str, owner: str, linked: Sequence[ModelRequirement]
) -> list[str]:
    lines = [f"The failed check is `{check_id}` of {owner}."]
    if not linked:
        return [*lines, "No requirement is linked to this check."]
    return [
        *lines,
        "It is linked to these requirements:",
        *(f"{r.number}. {r.text}" for r in linked),
    ]


def evidence_of(error: str) -> str:
    """An error without what differs between two runs of the same failure: paths, times, attempts."""
    for pattern, shown in _RUN_NOISE:
        error = pattern.sub(shown, error)
    return error


_RUN_NOISE = (
    (
        re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:?\d\d)?"),
        "<time>",
    ),
    (re.compile(r"(?<![\w.>])/(?:[\w.-]+/)+[\w.-]+"), "<path>"),
    (re.compile(r"\b0x[0-9a-fA-F]+\b"), "<address>"),
    (re.compile(r"\b\d+(\.\d+)? ?(seconds|second|ms)\b"), "<duration>"),
    (re.compile(r"\battempt \d+"), "attempt <n>"),
)

#: One first question and one independent second one for the same failure.
_ASKS_PER_QUESTION = 2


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
            *_named_check(TYPE_CHECK, f"function `{function}`", ()),
            "The strict type check (mypy --strict) refuses this function.",
            f"Its error: {type_error}",
        ]
    if failing is not None:
        # The test as it is run: the function's own against stand-ins, a sent-down one joined.
        own = failing in specs[function].done
        lines += [
            *_named_check(failing.id, *linked_requirements(contract, failing)),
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


# --- moved from frame.py ---


def digest_of(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _shape(node: ast.FunctionDef) -> tuple[str, str]:
    returns = ast.dump(node.returns) if node.returns else ""
    return ast.dump(node.args), returns


def _bindings(source: str) -> dict[str, list[tuple[str, str]]]:
    """What binds each name of a module: (module, symbol) of an import, else two empty texts."""
    found: dict[str, list[tuple[str, str]]] = {}
    queue: list[ast.AST] = [ast.parse(source)]
    while queue:
        node = queue.pop()
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                target = (alias.name if alias.asname else top, "")
                found.setdefault(alias.asname or top, []).append(target)
        elif isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            for alias in node.names:
                name = alias.asname or alias.name
                found.setdefault(name, []).append((module, alias.name))
        elif isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            found.setdefault(node.name, []).append(("", ""))
        else:
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                found.setdefault(node.id, []).append(("", ""))
            queue.extend(ast.iter_child_nodes(node))
    return found


def _two_types(
    stated: ast.FunctionDef,
    frame: dict[str, list[tuple[str, str]]],
    assembled: dict[str, list[tuple[str, str]]],
) -> str:
    """The first type name of a signature the frame and the assembled module may read differently."""
    annotations = [a.annotation for a in (*stated.args.args, *stated.args.kwonlyargs)]
    for annotation in (*annotations, stated.returns):
        if annotation is None:
            continue
        for node in ast.walk(annotation):
            if not isinstance(node, ast.Name):
                continue
            # A builtin means itself only while nothing in either module binds its name.
            rebound = node.id in frame or node.id in assembled or "*" in frame
            if hasattr(builtins, node.id) and not rebound:
                continue
            bound = frame.get(node.id, [])
            if len(bound) != 1 or bound != assembled.get(node.id) or "*" in frame:
                return node.id
    return ""


def refusal(contract: ModelGenerationContract, frame_source: str) -> tuple[str, str]:
    """The function and the reason the frame is refused for, or two empty texts."""
    if not contract.frame_digest:
        return "", "the contract pins no frame: its signatures cannot be checked"
    if digest_of(frame_source) != contract.frame_digest:
        return "", "the frame of the request is not the frame the contract pins"
    try:
        body = ast.parse(frame_source).body
    except SyntaxError as exc:
        return "", f"the frame does not parse: {exc}"
    frame, assembled = _bindings(frame_source), _bindings(header(contract))
    if twice := sorted(n for n, targets in assembled.items() if len(set(targets)) > 1):
        return next(iter(contract.functions())), (
            f"the import lines bind {twice[0]} to two different symbols"
        )
    for name, spec in contract.functions().items():
        found = [
            n
            for n in body
            if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name == name
        ]
        if len(found) != 1:
            return name, f"the frame defines {name} {len(found)} times, not once"
        node = found[0]
        if (
            not isinstance(node, ast.FunctionDef)
            or node.decorator_list
            or node.type_params
        ):
            return name, (
                f"{name} is async, decorated or has a type parameter list in the "
                "frame: a form the contract cannot state"
            )
        if len(frame[name]) != 1:
            return name, (
                f"{name} is bound again in the frame: a form the contract cannot state"
            )
        stated = ast.parse(f"{spec.signature()}\n    pass").body[0]
        assert isinstance(stated, ast.FunctionDef)
        if _shape(node) != _shape(stated):
            returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
            return name, (
                f"the signature of {name} differs: the frame has "
                f"({ast.unparse(node.args)}){returns}, the contract states "
                f"`{spec.signature()}`"
            )
        if other := _two_types(stated, frame, assembled):
            return name, (
                f"{other} in the signature of {name} is not one type: the frame must "
                "bind it once, by the import the assembled module uses"
            )
    return "", ""


# --- moved from state_codec.py ---

_STAGED: dict[str, str] = {}


def stage_row(row: ModelGenerationRow) -> None:
    """Hold the row the handler decided until the runtime takes it."""
    _STAGED[row.job_key] = row.model_dump_json()


class StateIoCodec:
    """encode, decode and the post-handle flush bridge."""

    def encode(self, state: ModelGenerationRow) -> bytes:
        return state.model_dump_json().encode("utf-8")

    def decode(self, raw: bytes | str) -> ModelGenerationRow:
        return ModelGenerationRow.model_validate_json(raw)

    def flush(self, cid: str) -> str | None:
        """The row the handler staged for ``cid`` this dispatch, or None."""
        return _STAGED.pop(cid, None)


# --- the handler ---

_REASKED_TEST = "asked again, no answer from a test runner"
_WORKFLOW = "workflow"
_IMPORTS = "imports"
_FRAME = "frame"
_CLOSED_LIST = "closed-list: "
_DEFINITION = "defined-in: "


def _gate_key(level: EnumGenerationLevel, item: str) -> str:
    return f"{level.value}:{item}"


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def conflicting_check_id(
    rows: tuple[ModelCheckRow, ...],
    pending: tuple[ModelRequestIds, ...],
    reserved: frozenset[str],
) -> str | None:
    """Name the check id that does not mean one check.

    rows holds one record for every typed check of a run: check_id, and text, the whole check without its id.
    pending holds, for each single test request still open, the ids of that request.
    reserved holds the ids that no typed check may bear.

    An id is in conflict when rows gives it two different texts, or when it stands twice within one pending
    request, or when it is reserved and a row bears it. Return the smallest id in conflict, or None when no
    id is in conflict. Equal copies of one row are no conflict, and neither is one id that stands in two
    separate requests.
    """
    conflicts: set[str] = set()
    texts: dict[str, str] = {}
    for row in rows:
        if row.check_id in reserved:
            conflicts.add(row.check_id)
        previous = texts.get(row.check_id)
        if previous is None:
            texts[row.check_id] = row.text
        elif previous != row.text:
            conflicts.add(row.check_id)
    for request in pending:
        seen: set[str] = set()
        for check_id in request.check_ids:
            if check_id in seen:
                conflicts.add(check_id)
            seen.add(check_id)
    if not conflicts:
        return None
    return min(conflicts)


def _check_text(check: ModelDoneCheck) -> str:
    """The whole typed check without its id; object keys sorted, so true stays apart from 1."""
    return json.dumps(check.model_dump(mode="json", exclude={"id"}), sort_keys=True)


def _clashing_id(
    contract: ModelGenerationContract,
    added: Mapping[str, tuple[ModelDoneCheck, ...]],
    origins: Mapping[str, ModelRepairOrigin],
    pending: Mapping[str, ModelPendingCall],
    proposal: ModelDoneCheck | None = None,
) -> str | None:
    """Put every typed check of a run, and a proposed one, to the decision."""
    checks = [
        *contract.checks(),
        *(check for group in added.values() for check in group),
        *(origin.check for origin in origins.values()),
        *([proposal] if proposal else []),
    ]
    return conflicting_check_id(
        rows=tuple(ModelCheckRow(check_id=c.id, text=_check_text(c)) for c in checks),
        pending=tuple(
            ModelRequestIds(check_ids=call.test_run.check_ids)
            for call in pending.values()
            if call.test_run
        ),
        reserved=frozenset({TYPE_CHECK}),
    )


def _end_event(state: ModelGenerationState, **named: object) -> ModelGenerationEnded:
    """Report the same pass and accounting on normal closure and stored-state refusal."""
    return ModelGenerationEnded.model_validate(
        {
            "run_id": state.run_id,
            "contract_hash": state.contract_hash,
            "outcome": state.outcome,
            "tries": state.tries,
            "tokens_in": state.tokens_in,
            "tokens_out": state.tokens_out,
            "continues_run_id": state.continues_run_id,
            "token_budget": state.token_budget,
            "total_tokens_in": state.prior_tokens_in + state.tokens_in,
            "total_tokens_out": state.prior_tokens_out + state.tokens_out,
            "calls_without_usage": state.calls_without_usage,
            "tokens_at_least": bool(state.calls_without_usage),
            "kept_functions": tuple(sorted(state.kept_functions & state.ready)),
            "ready_functions": tuple(sorted(state.ready)),
            "whole_attempt": state.whole_attempt,
            "added_imports": state.added_imports,
            **named,
        }
    )


class _Run:
    """One transition: a mutable copy of the state and what it sends."""

    def __init__(self, state: ModelGenerationState, at: datetime | None = None) -> None:
        self.base = state
        self.at = at
        self.defining_modules = state.defining_modules
        self.added_imports = state.added_imports
        self.contract = self.assembly_contract()
        self.specs = state.contract.functions()
        self.part_index = state.part_index
        self.sent = state.sent
        self.records = state.records
        self.now = state.emitted_at
        self.bodies = dict(state.bodies)
        self.candidates = dict(state.candidates)
        self.ready = set(state.ready)
        self.refuted = set(state.refuted)
        self.unproven_joined = state.unproven_joined
        self.proven = set(state.proven)
        self.added = dict(state.added_checks)
        self.origins = dict(state.origins)
        self.gates = dict(state.gates)
        self.pending = dict(state.pending)
        self.repairs = dict(state.repairs)
        self.stamp_first_asked()
        self.outcome = state.outcome
        self.prior_tokens_in = state.prior_tokens_in
        self.prior_tokens_out = state.prior_tokens_out
        self.kept = set(state.kept_functions)
        self.calls_without_usage = state.calls_without_usage
        self.tries = state.tries
        self.tokens_in = state.tokens_in
        self.tokens_out = state.tokens_out
        self.whole_attempt = state.whole_attempt
        self.whole_gate = state.whole_gate
        self.whole_bodies = dict(state.whole_bodies)
        self.whole_failed = state.whole_failed
        self.type_tool = state.type_tool
        self.typed_artifact = state.typed_artifact
        # The call whose late reply this step has already charged: its usage is not unknown.
        self.answered: str | None = None
        self.emissions: list[
            ModelGenerationEarlierRunDue
            | ModelDelegationRequest
            | ModelTestRunRequest
            | ModelGenerationTaskRequested
            | ModelGenerationVerdict
            | ModelGenerationEnded
        ] = []

    def stamp_first_asked(self) -> None:
        """A test command asked at no known time is counted from the first message that carries one."""
        if self.at is None:
            return
        for key, call in self.pending.items():
            if call.test_run is not None and call.first_asked_at is None:
                self.pending[key] = call.model_copy(update={"first_asked_at": self.at})

    def assembly_contract(self) -> ModelGenerationContract:
        """Only assembled sources gain imports. The pinned contract and frame stay intact."""
        contract = self.base.contract
        return contract.model_copy(
            update={"imports": (*contract.imports, *self.added_imports)}
        )

    def budget_spent(self) -> bool:
        budget = self.base.token_budget
        used = (
            self.prior_tokens_in
            + self.prior_tokens_out
            + self.tokens_in
            + self.tokens_out
        )
        return budget is not None and used >= budget

    def refuse_silent_wait(self, gate: str) -> None:
        """After every event: a run is closed, or some call of it is waited for."""
        if self.outcome is not None or self.pending:
            return
        level, item = gate.split(":", 1)
        self.close(
            EnumRunOutcome.STUCK,
            level=EnumGenerationLevel(level),
            item=item,
            error="no work was waiting for this open run",
        )

    def state(self) -> ModelGenerationState:
        phase = EnumRunPhase.BUILDING
        if self.outcome is not None:
            phase = EnumRunPhase.CLOSED
        elif any(c.earlier_run_id is not None for c in self.pending.values()):
            phase = EnumRunPhase.READING
        elif any(c.carried for c in self.pending.values()):
            phase = EnumRunPhase.VALIDATING
        elif self.pending and all(c.imports or c.proof for c in self.pending.values()):
            phase = EnumRunPhase.CHECKING
        return self.base.model_copy(
            update={
                "phase": phase,
                "prior_tokens_in": self.prior_tokens_in,
                "prior_tokens_out": self.prior_tokens_out,
                "kept_functions": frozenset(self.kept & self.ready),
                "calls_without_usage": self.calls_without_usage,
                "part_index": self.part_index,
                "sent": self.sent,
                "records": self.records,
                "defining_modules": self.defining_modules,
                "added_imports": self.added_imports,
                "emitted_at": self.now,
                "bodies": self.bodies,
                "candidates": self.candidates,
                "ready": frozenset(self.ready),
                "proven": frozenset(self.proven),
                "refuted": frozenset(self.refuted),
                "unproven_joined": self.unproven_joined,
                "added_checks": self.added,
                "origins": self.origins,
                "gates": self.gates,
                "pending": self.pending,
                "repairs": self.repairs,
                "outcome": self.outcome,
                "tries": self.tries,
                "tokens_in": self.tokens_in,
                "tokens_out": self.tokens_out,
                "whole_attempt": self.whole_attempt,
                "whole_gate": self.whole_gate,
                "whole_bodies": self.whole_bodies,
                "whole_failed": self.whole_failed,
                "type_tool": self.type_tool,
                "typed_artifact": self.typed_artifact,
            }
        )

    # -- sending -------------------------------------------------------------

    def _next_id(self) -> UUID:
        self.sent += 1
        return call_id(self.base.run_id, f"{self.base.contract_hash}:{self.sent}")

    def gate(self, level: EnumGenerationLevel, item: str) -> ModelGateState:
        key = _gate_key(level, item)
        return self.gates.get(key) or ModelGateState(level=level, item=item)

    def put_gate(self, gate: ModelGateState) -> None:
        self.gates[_gate_key(gate.level, gate.item)] = gate

    def send_delegation(
        self, function: str, prompt: str, call: ModelPendingCall
    ) -> None:
        if self.budget_spent():
            return
        correlation_id = self._next_id()
        request = ModelDelegationRequest(
            prompt=prompt,
            task_type="code_generation",
            correlation_id=correlation_id,
            emitted_at=self.now,
        )
        self.pending[str(correlation_id)] = call.model_copy(
            update={"delegation": request, "asked_at": self.at, "first_asked_at": None}
        )
        # A whole ask names no function: its part is the one whose functions it asks for.
        part = self.part_of(function or self.whole_names()[0])
        self.emissions.append(request)
        self.emissions.append(
            ModelGenerationTaskRequested(
                run_id=self.base.run_id,
                contract_hash=self.base.contract_hash,
                part=part,
                function=function,
                task_correlation_id=correlation_id,
                failing_check=call.asked_check,
            )
        )

    def send_tests(
        self,
        call: ModelPendingCall,
        level: EnumGenerationLevel,
        item: str,
        module: str,
        own: tuple[ModelDoneCheck, ...],
        down: tuple[ModelDoneCheck, ...] = (),
        stand_ins: bool = False,
        types: tuple[str, ...] = (),
    ) -> None:
        correlation_id = self._next_id()
        request = ModelTestRunRequest(
            correlation_id=correlation_id,
            run_id=self.base.run_id,
            contract_hash=self.base.contract_hash,
            level=level,
            item=item,
            module_source=module,
            joined_source=(
                module_source(
                    self.contract, self._joined_bodies(item), list(self.specs)
                )
                if down
                else ""
            ),
            test_source=level_test_source(self.contract, own, down, stand_ins),
            check_ids=(
                *(c.id for c in (*own, *down)),
                *((TYPE_CHECK,) if types else ()),
            ),
            type_sources=types,
            type_modules=tuple(
                sorted(
                    {m for modules in self.defining_modules.values() for m in modules}
                )
            )
            if types
            else (),
        )
        self.pending[str(correlation_id)] = call.model_copy(
            update={
                "test_run": request,
                "asked_at": self.at,
                "first_asked_at": self.at,
            }
        )
        self.emissions.append(request)

    def _joined_bodies(self, function: str) -> dict[str, str]:
        bodies = dict(self.bodies)
        if function in self.whole_bodies:
            return {**bodies, **self.whole_bodies}
        if function in self.candidates:
            bodies[function] = self.candidates[function]
        return bodies

    def read_earlier(self, earlier_run_id: UUID) -> None:
        correlation_id = self._next_id()
        self.pending[str(correlation_id)] = ModelPendingCall(
            gate=_gate_key(EnumGenerationLevel.WORKFLOW, _WORKFLOW),
            earlier_run_id=earlier_run_id,
            asked_at=self.at or self.now,
        )
        self.emissions.append(
            GenerationEarlierRunDue(
                correlation_id=correlation_id,
                run_id=self.base.run_id,
                earlier_run_id=earlier_run_id,
            )
        )

    def on_earlier(self, reply: ModelGenerationEarlierRunFound) -> None:
        earlier = reply.run
        reason = reply.unread
        if not reason:
            if earlier is None or earlier.run_id != reply.earlier_run_id:
                reason = "no matching stored run"
            elif earlier.outcome is None:
                reason = "the run is still open"
            elif earlier.contract.task != self.contract.task:
                reason = "the run belongs to another task"
            else:
                reason = earlier.distrust()
        if reason:
            self.close(
                EnumRunOutcome.REFUSED,
                error=f"earlier run {reply.earlier_run_id}: {reason}",
            )
            return
        assert earlier is not None
        self.prior_tokens_in = earlier.prior_tokens_in + earlier.tokens_in
        self.prior_tokens_out = earlier.prior_tokens_out + earlier.tokens_out
        self.calls_without_usage = earlier.calls_without_usage
        self.candidates = carried_bodies(earlier, self.contract)
        self.begin_checks()

    def begin_checks(self) -> None:
        if self.contract.imports:
            self.check_imports()
        else:
            self.prove_first()

    def check_imports(self) -> None:
        """The contract's import lines are run by the test effect before the first task."""
        checks = import_checks(self.contract)
        correlation_id = self._next_id()
        request = ModelTestRunRequest(
            correlation_id=correlation_id,
            run_id=self.base.run_id,
            contract_hash=self.base.contract_hash,
            level=EnumGenerationLevel.FUNCTION,
            item=_IMPORTS,
            module_source="",
            test_source=import_test_source(self.contract),
            check_ids=tuple(checks),
        )
        self.pending[str(correlation_id)] = ModelPendingCall(
            gate=_gate_key(EnumGenerationLevel.FUNCTION, _IMPORTS),
            imports=True,
            test_run=request,
            asked_at=self.at,
            first_asked_at=self.at,
        )
        self.emissions.append(request)

    def on_imports(self, results: ModelTestRunCompleted) -> None:
        checks = import_checks(self.contract)
        for result in results.results:
            if not result.passed:
                self.close(
                    EnumRunOutcome.REFUSED,
                    level=EnumGenerationLevel.FUNCTION,
                    item=_IMPORTS,
                    test=result.check_id,
                    error=f"{checks[result.check_id][0]}: {result.error}",
                )
                return
        lines = dict.fromkeys(
            line for r in results.results for line in r.detail.splitlines()
        )
        # The module inventory used to warn about omitted enums grants no imports.
        definitions: dict[str, set[str]] = {}
        for line in lines:
            if line.startswith(_DEFINITION):
                name, _, module = line.removeprefix(_DEFINITION).partition(" ")
                if name.isidentifier() and all(
                    p.isidentifier() for p in module.split(".")
                ):
                    definitions.setdefault(name, set()).add(module)
        self.defining_modules = {n: tuple(sorted(ms)) for n, ms in definitions.items()}
        self.records = tuple(
            x for x in lines if not x.startswith((_CLOSED_LIST, _DEFINITION))
        )
        self.prove_first(
            tuple(
                x.removeprefix(_CLOSED_LIST)
                for x in lines
                if x.startswith(_CLOSED_LIST)
            )
        )

    def unshown_list(self, found: tuple[str, ...] = ()) -> tuple[str, str] | None:
        """A closed list a rule names that no question would show."""
        shown = {r.split(" (enum): ")[0] for r in self.records if " (enum): " in r}
        texts = [("", self.contract.task)]
        texts += [(name, spec.rule()) for name, spec in self.specs.items()]
        for function, text in texts:
            # Every enum type an imported module holds, and every name of the enum form.
            listed = [n for n in found if re.search(rf"\b{re.escape(n)}\b", text)]
            for named in (*listed, *re.findall(r"\bEnum[A-Z][A-Za-z0-9_]*", text)):
                if named not in shown:
                    return function, named
        return None

    def first_checks(self, function: str) -> tuple[ModelDoneCheck, ...]:
        """The checks that can run before any model call: the function's own, and each joined or
        runtime check of a function that reaches no other function of the contract."""
        spec = self.specs[function]
        if any(c in self.specs and c != function for c in spec.calls):
            return spec.done
        levels = (*(p.level for p in self.contract.parts), self.contract.workflow)
        joined = (c for level in (*levels, self.contract.runtime) for c in level.done)
        return (*spec.done, *(c for c in joined if c.function == function))

    def prove_first(self, closed_lists: tuple[str, ...] = ()) -> None:
        """Before any model call: every function check is put to every planted wrong version."""
        if gap := self.unshown_list(closed_lists):
            self.close(
                EnumRunOutcome.REFUSED,
                level=EnumGenerationLevel.FUNCTION,
                item=gap[0] or _IMPORTS,
                function=gap[0],
                error=(
                    f"the closed list {gap[1]} is named, and no question shows it: "
                    "an import line must bring it in"
                ),
            )
            return
        frame_types: tuple[str, ...] = (
            self.base.frame_source,
            type_source(self.contract, {}),
        )
        runnable = {c.id for name in self.specs for c in self.first_checks(name)}
        self.unproven_joined = tuple(
            c.id for c in self.contract.checks() if c.id not in runnable
        )
        for name, spec in self.specs.items():
            for wrong in spec.wrong_versions():
                self.send_tests(
                    ModelPendingCall(
                        function=name,
                        gate=_gate_key(EnumGenerationLevel.FUNCTION, name),
                        proof=True,
                        frame=bool(frame_types),
                    ),
                    EnumGenerationLevel.FUNCTION,
                    name,
                    lone_module_source(self.contract, name, wrong),
                    self.first_checks(name),
                    stand_ins=True,
                    types=frame_types,
                )
                frame_types = ()

    def refused_frame(self, results: ModelTestRunCompleted) -> bool:
        """Whether the frame or its typed stand-ins fail the type check, closing the run if so."""
        result = next(r for r in results.results if r.check_id == TYPE_CHECK)
        if result.passed:
            return False
        self.close(
            EnumRunOutcome.REFUSED,
            level=EnumGenerationLevel.FUNCTION,
            item=_FRAME,
            test=TYPE_CHECK,
            error=f"the frame fails the strict type check: {result.error}",
        )
        return True

    def unjudged_types(
        self, call: ModelPendingCall, results: ModelTestRunCompleted
    ) -> str:
        """Why the type verdict judges nothing, or an empty text; the frame's fixes the tool."""
        assert call.test_run is not None
        if TYPE_CHECK not in call.test_run.check_ids:
            return ""
        result = next(r for r in results.results if r.check_id == TYPE_CHECK)
        try:
            identity = ModelTypeIdentity.model_validate_json(result.detail)
        except ValueError:
            return "the type verdict names no sources, settings and tool"
        if identity.sources != sources_digest(call.test_run.type_sources):
            return "the type verdict is of other sources"
        tool = f"{identity.settings} {identity.tool} {identity.modules}"
        if call.frame:
            self.type_tool = tool
        elif tool != self.type_tool:
            return "the type settings, tool or imported modules changed during the run"
        return ""

    def on_planted(
        self, call: ModelPendingCall, results: ModelTestRunCompleted
    ) -> None:
        """A wrong version ran; the first model call waits for all of them."""
        self.refuted |= {
            r.check_id
            for r in results.results
            if not r.passed and r.failure == EnumCheckFailure.ASSERTION
        }
        waiting = [c for c in self.pending.values() if c.proof]
        if any(c.function == call.function for c in waiting):
            return
        done = self.first_checks(call.function)
        if left := [c for c in done if c.id not in self.refuted]:
            test = left[0].id
            said = next((r.error for r in results.results if r.check_id == test), "")
            self.close(
                EnumRunOutcome.REFUSED,
                level=EnumGenerationLevel.FUNCTION,
                item=call.function,
                function=call.function,
                test=test,
                error=(
                    "a gap of the contract: no wrong body fails at the assertion of "
                    f"this check ({said or 'the wrong body passes it'})"
                ),
            )
        elif not waiting:
            self.validate_carried()

    def validate_carried(self) -> None:
        """All earlier candidates face the new rules before any new model call."""
        for name, body in list(self.candidates.items()):
            reason = self.forbidden(name, body)
            if not reason:
                try:
                    ast.parse(function_source(self.specs[name], body))
                except SyntaxError as exc:
                    reason = str(exc)
            if reason:
                gate = self.gate(EnumGenerationLevel.FUNCTION, name)
                self.put_gate(
                    gate.model_copy(
                        update={"errors": {self.specs[name].done[0].id: reason}}
                    )
                )
                del self.candidates[name]
            else:
                self.test_function(name, "", carried=True)
        if not self.pending:
            self.start_part()

    def on_carried(
        self, call: ModelPendingCall, results: ModelTestRunCompleted
    ) -> None:
        name = call.function
        body = self.candidates.pop(name)
        errors = {r.check_id: r.error for r in results.results if not r.passed}
        gate = self.gate(EnumGenerationLevel.FUNCTION, name)
        passing = self.all_checks(name) - errors.keys()
        self.emissions.append(
            ModelGenerationVerdict(
                run_id=self.base.run_id,
                contract_hash=self.base.contract_hash,
                level=gate.level,
                item=name,
                passed=tuple(sorted(passing)),
                failed=tuple(sorted(errors)),
                kept=not errors,
            )
        )
        if errors:
            self.put_gate(gate.model_copy(update={"errors": errors}))
        else:
            self.bodies[name] = body
            self.ready.add(name)
            self.kept.add(name)
            checks = self.all_checks(name)
            self.proven |= checks & self.refuted
            self.put_gate(
                gate.model_copy(
                    update={
                        "status": EnumGateStatus.PASSED,
                        "passing": checks,
                        "seen": frozenset({checks}),
                    }
                )
            )
        if not self.pending:
            self.start_part()

    def start_part(self) -> None:
        for spec in self.contract.parts[self.part_index].functions:
            if spec.name in self.ready:
                continue
            gate = self.gate(EnumGenerationLevel.FUNCTION, spec.name)
            if gate.errors:
                self.ask_next(gate, spec.name, set(gate.errors))
                continue
            self.send_delegation(
                spec.name,
                task_prompt(
                    self.contract, spec.name, self.bodies, records=self.records
                ),
                ModelPendingCall(
                    function=spec.name,
                    gate=_gate_key(EnumGenerationLevel.FUNCTION, spec.name),
                ),
            )
        self.join_when_ready()

    def test_function(
        self,
        function: str,
        asked: str,
        baseline: bool = False,
        *,
        carried: bool = False,
        import_retried: bool = False,
        recheck: bool = False,
    ) -> None:
        body = self.candidates.get(function) or self.bodies[function]
        if baseline:
            body = self.bodies[function]
        spec = self.specs[function]
        self.send_tests(
            ModelPendingCall(
                function=function,
                gate=_gate_key(EnumGenerationLevel.FUNCTION, function),
                asked_check=asked,
                baseline=baseline,
                carried=carried,
                import_retried=import_retried,
                recheck=recheck,
            ),
            EnumGenerationLevel.FUNCTION,
            function,
            lone_module_source(self.contract, function, body),
            spec.done,
            self.added.get(function, ()),
            stand_ins=True,
            types=() if baseline else (type_source(self.contract, {function: body}),),
        )

    def level_checks(self, gate: ModelGateState) -> tuple[ModelDoneCheck, ...]:
        if gate.level is EnumGenerationLevel.WORKFLOW:
            return (*self.contract.workflow.done, *self.contract.runtime.done)
        part = next(p for p in self.contract.parts if p.name == gate.item)
        return (*part.level.done, *self.added.get(_gate_key(gate.level, gate.item), ()))

    def part_of(self, function: str) -> str:
        return next(
            p.name
            for p in self.contract.parts
            if function in {f.name for f in p.functions}
        )

    def test_level(self, level: EnumGenerationLevel, part: str = "") -> None:
        item = _WORKFLOW
        if level is EnumGenerationLevel.PART:
            item = part or self.contract.parts[self.part_index].name
        gate = self.gate(level, item)
        key = _gate_key(level, item)
        asked = next(
            (
                o.check.id
                for o in self.origins.values()
                if o.gate == key and o.check.returns_type is None
            ),
            "",
        )
        self.send_tests(
            ModelPendingCall(gate=key, asked_check=asked),
            level,
            item,
            assembled := module_source(self.contract, self.bodies, list(self.specs)),
            self.level_checks(gate),
            types=(assembled,),
        )

    # -- closing -------------------------------------------------------------

    def unanswered_models(self) -> int:
        """Model calls still out whose usage nobody reported: the total is then a lower bound."""
        return sum(
            c.delegation is not None and key != self.answered
            for key, c in self.pending.items()
        )

    def close(
        self, outcome: EnumRunOutcome, *, ends_now: bool = False, **named: object
    ) -> None:
        if outcome is EnumRunOutcome.TESTS_PASSED:
            source = module_source(self.contract, self.bodies, list(self.specs))
            if _digest(source) != self.typed_artifact:
                outcome = EnumRunOutcome.UNSERVED
                named = {"error": "the assembled source was not type checked"}
        if self.budget_spent() and outcome in (
            EnumRunOutcome.STUCK,
            EnumRunOutcome.UNSERVED,
            EnumRunOutcome.UNASSIGNED,
        ):
            # Do not cancel an answer or a test already in flight when spending stops,
            # unless a test has had its whole wait: that ends the run in this step.
            spent = "the token budget is exhausted"
            if ends_now:
                spent = f"{named['error']}; {spent}"
            elif self.pending:
                return
            outcome = EnumRunOutcome.UNFINISHED
            named["error"] = spent
        self.outcome = outcome
        self.calls_without_usage += self.unanswered_models()
        self.pending = {}
        proof: dict[str, object] = {}
        if outcome is EnumRunOutcome.TESTS_PASSED:
            source = module_source(self.contract, self.bodies, list(self.specs))
            proof = {
                "module_source": source,
                "artifact_digest": _digest(source),
                "check_revision": self.check_revision(),
                "child_obligations": self.child_obligations(),
                "unproven_checks": tuple(
                    c for c in self.unproven_joined if c not in self.proven
                ),
            }
        self.emissions.append(_end_event(self.state(), **proof, **named))

    def check_revision(self) -> str:
        """The digest of every check the artifact was judged by, the added ones too."""
        checks = [*self.contract.checks()]
        for item in sorted(self.added):
            checks.extend(self.added[item])
        return _digest("\n".join(c.model_dump_json() for c in checks))

    def child_obligations(self) -> tuple[str, ...]:
        """What a runtime verdict answers for: every level below and each runtime check."""
        return (
            *(f"function:{name}" for name in self.specs),
            *(f"part:{part.name}" for part in self.contract.parts),
            _WORKFLOW,
            *(f"runtime:{check.id}" for check in self.contract.runtime.done),
        )

    # -- proof and dependants --------------------------------------------------

    def gate_checks(self, gate: ModelGateState) -> tuple[ModelDoneCheck, ...]:
        """The checks proven at this gate; a value check sent down is proven where it came from."""
        if gate.level is EnumGenerationLevel.FUNCTION:
            boundary = (
                c for c in self.added.get(gate.item, ()) if c.returns_type is not None
            )
            return (*self.specs[gate.item].done, *boundary)
        return self.level_checks(gate)

    def unproven(self, gate: ModelGateState) -> tuple[ModelDoneCheck, ...]:
        return tuple(c for c in self.gate_checks(gate) if c.id not in self.proven)

    def wrong_version(self, function: str, version: int) -> str:
        versions = self.specs[function].wrong_versions()
        return versions[min(version, len(versions) - 1)]

    def prove(self, gate: ModelGateState, version: int = 0) -> None:
        """Run a wrong body beside the passing one, against the checks not yet proven."""
        unproven = self.unproven(gate)
        # A boundary check asks only for a type: its wrong body returns none, in a run of its own.
        valued = tuple(c for c in unproven if c.returns_type is None)
        checks = valued or unproven
        wrong = {
            c.function: self.wrong_version(c.function, version)
            if valued
            else "return object()"
            for c in checks
        }
        key = _gate_key(gate.level, gate.item)
        if gate.level is EnumGenerationLevel.FUNCTION:
            function = gate.item
            module = lone_module_source(self.contract, function, wrong[function])
        else:
            function = ""
            module = module_source(
                self.contract, {**self.bodies, **wrong}, list(self.specs)
            )
        self.send_tests(
            ModelPendingCall(
                function=function, gate=key, confirm=True, version=version
            ),
            gate.level,
            gate.item,
            module,
            checks,
            stand_ins=gate.level is EnumGenerationLevel.FUNCTION,
        )

    def on_proof(self, call: ModelPendingCall, results: ModelTestRunCompleted) -> None:
        gate = self.gates[call.gate]
        self.proven |= proven_by(
            gate.passing, {r.check_id: r.failure for r in results.results}
        )
        sent = {r.check_id for r in results.results}
        if left := [c for c in self.unproven(gate) if c.id in sent]:
            after = call.version + 1
            if any(
                c.returns_type is None
                and after < len(self.specs[c.function].wrong_versions())
                for c in left
            ):
                self.prove(gate, after)
                return
            check = left[0]
            said = next(r for r in results.results if r.check_id == check.id)
            self.close(
                EnumRunOutcome.REFUSED,
                level=gate.level,
                item=gate.item,
                function=check.function,
                test=check.id,
                error=(
                    "a gap of the contract: no wrong body fails at the assertion of "
                    f"this check ({said.error or 'the wrong body passes it'})"
                ),
            )
            return
        self.passed(gate)

    def stated_callees(self, checks: tuple[ModelDoneCheck, ...]) -> set[str]:
        return {call.function for c in checks for call in c.stated_calls()}

    def callees(self, function: str) -> set[str]:
        """Every function of the contract this one calls: declared, whether or not a check does."""
        spec = self.specs[function]
        called = self.stated_callees(spec.done) | set(spec.calls)
        return called & (self.specs.keys() - {function})

    def parts_reaching(self, function: str) -> list[str]:
        """Every tested part whose declared calls reach the function."""
        calls = {name: self.callees(name) for name in self.specs}
        reach = reaching(function, calls)
        found = []
        for part in self.contract.parts:
            if _gate_key(EnumGenerationLevel.PART, part.name) not in self.gates:
                continue
            names = {f.name for f in part.functions}
            names |= {c.function for c in part.level.done}
            if names & reach:
                found.append(part.name)
        return found

    def body_changed(self, function: str) -> None:
        """Every tested part whose stated calls reach the function is to be tested again."""
        for part in self.parts_reaching(function):
            key = _gate_key(EnumGenerationLevel.PART, part)
            self.put_gate(
                self.gates[key].model_copy(
                    update={"status": EnumGateStatus.OPEN, "passing": frozenset()}
                )
            )

    # -- the rule ------------------------------------------------------------

    def named_check(self, function: str, test: str) -> ModelDoneCheck | None:
        """The function's check of this id; None for the type check, which is no check of it."""
        if test == TYPE_CHECK:
            return None
        checks = (*self.specs[function].done, *self.added.get(function, ()))
        return next(c for c in checks if c.id == test)

    def context_of(self, function: str, check: ModelDoneCheck | None) -> str:
        """The contract part, the present callees and the check code a question stands on."""
        spec = self.specs[function]
        code = "mypy --strict"
        linked: tuple[ModelRequirement, ...] = ()
        if check is not None:
            code = one_test(check, "module", self.specs)
            linked = linked_requirements(self.contract, check)[1]
        return digest_of(
            json.dumps(
                [
                    spec.signature(),
                    spec.rule(),
                    [(r.number, r.text) for r in linked],
                    [
                        (c, self.bodies.get(c, ""))
                        for c in sorted(self.callees(function))
                    ],
                    code,
                ]
            )
        )

    def question_key(self, function: str, test: str, error: str) -> str:
        """One failure: the check, what it stands on and what was seen. No rejected answer is in it."""
        record = self.repairs.get(function)
        seen = record.observed.get(digest_of(error)) if record else None
        context = self.context_of(function, self.named_check(function, test))
        refused = record.refused if record else ""
        return digest_of(
            json.dumps([test, context, seen or evidence_of(error), refused])
        )

    def may_ask(self, gate: ModelGateState, function: str, test: str) -> bool:
        record = self.repairs.get(function)
        if record is None:
            return True
        key = self.question_key(function, test, gate.errors.get(test, ""))
        return record.asked.get(key, 0) < _ASKS_PER_QUESTION

    def observe(self, function: str, results: ModelTestRunCompleted) -> None:
        """Keep the typed observation of each failed case beside the text of its error."""
        seen = {
            digest_of(r.error): r.observation.model_dump_json()
            for r in results.results
            if r.observation is not None and not r.passed
        }
        if seen:
            record = self.repairs.get(function) or ModelRepairRecord()
            self.repairs[function] = record.model_copy(
                update={"observed": {**record.observed, **seen}}
            )

    def keep_answer_of(self, function: str, test: str, body: str) -> None:
        """A rejected answer, the context it was judged in and who gave it."""
        record = self.repairs.get(function) or ModelRepairRecord()
        self.repairs[function] = record.model_copy(
            update={
                "check_id": test,
                "answer": body,
                "answer_digest": digest_of(body),
                "refused": "",
                "answer_context": self.context_of(
                    function, self.named_check(function, test)
                ),
            }
        )

    def moved(self, function: str) -> bool:
        """Whether the saved answer was judged on another context than the present one."""
        record = self.repairs.get(function)
        if record is None or not record.answer:
            return False
        checks = (*self.specs[function].done, *self.added.get(function, ()))
        if record.check_id not in {TYPE_CHECK, *(c.id for c in checks)}:
            return False
        check = self.named_check(function, record.check_id)
        return record.answer_context != self.context_of(function, check)

    def ask_again(
        self, gate: ModelGateState, function: str, check: ModelDoneCheck | None
    ) -> None:
        test = check.id if check else TYPE_CHECK
        self.put_gate(gate.model_copy(update={"status": EnumGateStatus.OPEN}))
        error = gate.errors.get(test, "")
        context = self.context_of(function, check)
        record = self.repairs.get(function) or ModelRepairRecord()
        if gate.level is EnumGenerationLevel.FUNCTION and self.moved(function):
            # What the answer was judged on has changed: check it again before a model is asked.
            saved = record.check_id
            self.repairs[function] = record.model_copy(
                update={
                    "answer_context": self.context_of(
                        function, self.named_check(function, saved)
                    )
                }
            )
            self.candidates[function] = record.answer
            self.test_function(function, saved, recheck=True)
            return
        key = self.question_key(function, test, error)
        asked = record.asked.get(key, 0)
        if asked >= _ASKS_PER_QUESTION:
            self.close(
                EnumRunOutcome.STUCK,
                level=gate.level,
                item=gate.item,
                function=function,
                test=test,
                error=f"no new question: this failure was asked {asked} times: {error}",
            )
            return
        prompt = task_prompt(
            self.contract,
            function,
            self.bodies,
            check,
            error if check else "",
            # The second question of a failure is drawn without the answers to the first.
            []
            if asked
            else [
                (a.body, a.error if a.check_id == test else "a failing check")
                for a in gate.failed_answers
            ],
            self.records,
            type_error="" if check else error,
        )
        call = ModelPendingCall(
            function=function,
            gate=_gate_key(gate.level, gate.item),
            asked_check=test,
        )
        self.send_delegation(function, prompt, call)
        sent = [c.delegation for c in self.pending.values() if c.delegation]
        if not sent or sent[-1].prompt != prompt:
            return
        inputs = (
            []
            if check is None
            else [a.model_dump(mode="json") for a in check.arguments]
        )
        # Stored with the row, which is written before the question leaves.
        self.repairs[function] = record.model_copy(
            update={
                "check_id": test,
                "input_digest": digest_of(json.dumps(inputs)),
                "context_digest": context,
                "question_digest": digest_of(prompt),
                "settings": sent[-1].model_dump_json(
                    include={"task_type", "max_tokens"}
                ),
                "asked": {**record.asked, key: asked + 1},
            }
        )

    def stuck(self, gate: ModelGateState, function: str, test: str) -> None:
        self.close(
            EnumRunOutcome.STUCK,
            level=gate.level,
            item=gate.item,
            function=function,
            test=test,
            error=gate.errors.get(test, ""),
        )

    def blamed(
        self, gate: ModelGateState
    ) -> tuple[str, dict[str, tuple[str, str, int, str, dict[str, str]]]]:
        """The failing check to act on (or none) and what the trace recorded for each."""
        checks = {c.id: c for c in self.level_checks(gate)}
        found: dict[str, tuple[str, str, int, str, dict[str, str]]] = {}
        for check_id in (c for c in checks if c not in gate.passing):
            record = gate.blames.get(check_id)
            kind, name, depth, why, args = (
                json.loads(record)
                if record
                else ("unassigned", checks[check_id].function, 0, "", {})
            )
            found[check_id] = (kind, name, depth, why, args)
        order = list(self.specs)
        ranked = {
            c: (f[0], f[2], order.index(f[1]) if f[1] in order else len(order))
            for c, f in found.items()
        }
        return choose_blame(ranked, gate.asked), found

    def repair_from_above(self, gate: ModelGateState) -> None:
        """A part or workflow fault: send the function at fault a new test and see it fail there first.

        The level's test recorded the calls behind each failure. A helper that failed its own contract on
        them is repaired before any caller, a caller only when its helpers pass or it made no call, and what
        neither shows is unassigned: it ends the run with no model call.
        """
        checks = {c.id: c for c in self.level_checks(gate)}
        test, found = self.blamed(gate)
        if not test:
            test = sorted(found)[0]
            _, name, _, why, _ = found[test]
            self.close(
                EnumRunOutcome.UNASSIGNED,
                level=gate.level,
                item=gate.item,
                function=name,
                test=test,
                error=why or gate.errors.get(test, ""),
            )
            return
        kind, function, _, why, args = found[test]
        check = checks[test]
        if kind == "helper":
            try:
                made = self.boundary_check(check, function, args)
            except (ValueError, KeyError) as exc:
                self.close(
                    EnumRunOutcome.UNASSIGNED,
                    level=gate.level,
                    item=gate.item,
                    function=function,
                    test=test,
                    error=f"the recorded call is no typed input: {exc}",
                )
                return
            if isinstance(made, str):
                self.close(
                    EnumRunOutcome.REFUSED,
                    level=gate.level,
                    item=gate.item,
                    function=function,
                    test=made,
                    error=f"the proposed check id {made!r} does not name one check",
                )
                return
            check = made
        if gate.tries >= self.base.limits.max_tries_without_progress:
            self.stuck(gate, function, test)
            return
        asked = dict(gate.asked)
        asked[test] = asked.get(test, 0) + 1
        self.put_gate(gate.model_copy(update={"asked": asked}))
        lower = [function]
        if gate.level is EnumGenerationLevel.WORKFLOW:
            # One level down is the part; its new test runs before the workflow is tested again.
            lower.append(_gate_key(EnumGenerationLevel.PART, self.part_of(function)))
        for item in lower:
            if check.id not in {c.id for c in self.added.get(item, ())}:
                self.added[item] = (*self.added.get(item, ()), check)
        self.origins[function] = ModelRepairOrigin(
            gate=_gate_key(gate.level, gate.item),
            check=check,
            previous_body=self.bodies[function],
        )
        self.ready.discard(function)
        self.kept.discard(function)
        self.candidates.pop(function, None)
        lone = self.gate(EnumGenerationLevel.FUNCTION, function)
        self.put_gate(
            lone.model_copy(
                update={
                    "status": EnumGateStatus.OPEN,
                    "passing": frozenset(c.id for c in self.specs[function].done),
                    "seen": frozenset(),
                    "tries": 0,
                    "failed_answers": (),
                }
            )
        )
        self.test_function(function, check.id, baseline=True)

    def boundary_check(
        self, above: ModelDoneCheck, helper: str, args: dict[str, str]
    ) -> ModelDoneCheck | str:
        """The new test of a helper: the exact inputs it was called with give a value of its type.

        Its id carries the digest of the whole check. A text is the id that does not name one check.
        """
        spec = self.specs[helper]
        proposal = ModelDoneCheck.model_validate(
            {
                "id": f"at_{helper}_{above.id}",
                "function": helper,
                "requirements": [spec.requirements[0].number],
                "arguments": [
                    {
                        "name": p.name,
                        "value": {"type": p.type, "value": json.loads(args[p.name])},
                    }
                    for p in spec.parameters
                ],
                "returns_type": spec.result,
                "source": above.source,
            }
        )
        digest = _digest(_check_text(proposal))[:16]
        check = proposal.model_copy(update={"id": f"gen_{proposal.id}__{digest}"})
        clash = _clashing_id(
            self.contract, self.added, self.origins, self.pending, check
        )
        return check if clash is None else clash

    # -- the whole attempt ---------------------------------------------------

    def part_functions(self, part: str) -> list[str]:
        return [
            f.name for p in self.contract.parts if p.name == part for f in p.functions
        ]

    def goes_in_circles(self, gate: ModelGateState) -> bool:
        return (
            not self.budget_spent()
            and self.whole_attempt is EnumWholeAttempt.NOT_USED
            and gate.tries < self.base.limits.max_tries_without_progress
            and oscillates(gate.history)
        )

    def start_whole(self, gate: ModelGateState, function: str) -> None:
        """Ask once for every function of the part; the stored row keeps that it was asked."""
        names = self.part_functions(self.part_at_fault(gate, function))
        if self.kept.intersection(names):
            # A whole-part request would ask for a verified continuation body again.
            if gate.level is EnumGenerationLevel.FUNCTION:
                self.ask_next(gate, function, set(gate.errors))
            else:
                self.repair_from_above(gate)
            return
        self.whole_attempt = EnumWholeAttempt.PENDING
        self.whole_gate = _gate_key(gate.level, gate.item)
        self.whole_failed = False
        # Calls still open for these functions are superseded; a late answer to one is dropped.
        self.pending = {
            key: call
            for key, call in self.pending.items()
            if call.proof or call.function not in names
        }
        for name in names:
            self.candidates.pop(name, None)
        failing = gate.history[-1].split("#", 1)[1]
        self.send_delegation(
            "",
            whole_prompt(self.contract, names, self.bodies, failing, self.records),
            ModelPendingCall(gate=self.whole_gate, whole=True),
        )

    def part_at_fault(self, gate: ModelGateState, function: str = "") -> str:
        """The part of a gate; a workflow's is the part of its first failing check."""
        if gate.level is EnumGenerationLevel.PART:
            return gate.item
        if gate.level is EnumGenerationLevel.FUNCTION:
            return self.part_of(function or gate.item)
        failed = gate.history[-1].split("#", 1)[1].split(",")[0]
        check = next(c for c in self.level_checks(gate) if c.id == failed)
        return self.part_of(check.function)

    def whole_names(self) -> list[str]:
        return self.part_functions(self.part_at_fault(self.gates[self.whole_gate]))

    def on_whole_answer(self, content: str) -> None:
        """Every check of the part runs on the whole answer; a refused answer runs none."""
        names = self.whole_names()
        bodies = extract_bodies(content, names)
        if set(bodies) != set(names) or any(
            self.forbidden(name, body) for name, body in bodies.items()
        ):
            self.reject_whole()
            return
        self.whole_bodies = bodies
        for name in names:
            self.send_tests(
                ModelPendingCall(
                    function=name,
                    gate=_gate_key(EnumGenerationLevel.FUNCTION, name),
                    whole=True,
                ),
                EnumGenerationLevel.FUNCTION,
                name,
                lone_module_source(self.contract, name, bodies[name]),
                self.specs[name].done,
                self.added.get(name, ()),
                stand_ins=True,
                types=(type_source(self.contract, {name: bodies[name]}),),
            )

    def send_whole_level(self, level: EnumGenerationLevel, item: str) -> None:
        self.send_tests(
            ModelPendingCall(gate=_gate_key(level, item), whole=True),
            level,
            item,
            assembled := module_source(
                self.contract, {**self.bodies, **self.whole_bodies}, list(self.specs)
            ),
            self.level_checks(self.gate(level, item)),
            types=(assembled,),
        )

    def on_whole_tests(
        self, call: ModelPendingCall, results: ModelTestRunCompleted
    ) -> None:
        """The same ladder as single answers: functions, then the part, then the workflow."""
        self.whole_failed |= not all(r.passed for r in results.results)
        if call.gate.startswith(EnumGenerationLevel.WORKFLOW.value):
            assert call.test_run is not None
            if all(r.passed for r in results.results):
                self.typed_artifact = _digest(call.test_run.type_sources[0])
        if any(c.whole for c in self.pending.values()):
            return
        stage = EnumGenerationLevel(call.gate.split(":")[0])
        if self.whole_failed:
            self.reject_whole()
        elif stage is EnumGenerationLevel.FUNCTION:
            names = self.whole_names()
            own = self.part_of(names[0])
            reached = (p for name in names for p in self.parts_reaching(name))
            for part in dict.fromkeys((own, *reached)):
                self.send_whole_level(EnumGenerationLevel.PART, part)
        elif stage is EnumGenerationLevel.PART and self.whole_gate.startswith(
            EnumGenerationLevel.WORKFLOW.value
        ):
            self.send_whole_level(EnumGenerationLevel.WORKFLOW, _WORKFLOW)
        else:
            self.accept_whole()

    def accept_whole(self) -> None:
        bodies, self.whole_bodies = self.whole_bodies, {}
        self.whole_attempt = EnumWholeAttempt.CHANGED
        for name, body in bodies.items():
            changed = self.bodies.get(name) != body
            self.bodies[name] = body
            self.origins.pop(name, None)
            self.ready.discard(name)
            if changed:
                self.body_changed(name)
        part = self.part_of(next(iter(bodies)))
        key = _gate_key(EnumGenerationLevel.PART, part)
        if key in self.gates:
            self.put_gate(
                self.gates[key].model_copy(
                    update={"status": EnumGateStatus.OPEN, "passing": frozenset()}
                )
            )
        for name in bodies:
            lone = self.gate(EnumGenerationLevel.FUNCTION, name)
            self.passed(
                lone.model_copy(
                    update={
                        "status": EnumGateStatus.PASSED,
                        "passing": self.all_checks(name),
                    }
                )
            )

    def reject_whole(self) -> None:
        """The attempt counts as a try; repair of single functions goes on where it stood."""
        names = self.whole_names()
        self.whole_bodies = {}
        self.whole_attempt = EnumWholeAttempt.REJECTED
        gate = self.gates[self.whole_gate]
        gate = gate.model_copy(update={"tries": gate.tries + 1})
        self.put_gate(gate)
        failing = gate.history[-1].split("#", 1)[1].split(",")
        spent = (
            gate.level is EnumGenerationLevel.FUNCTION
            and gate.tries >= self.base.limits.max_tries_without_progress
        )
        # A run that ends here asks nothing more.
        for name in () if spent else names:
            # The function the gate itself asks about is taken up by the next step below.
            if _gate_key(EnumGenerationLevel.FUNCTION, name) != self.whole_gate:
                self.take_up(name)
        self.after_rejected(gate, failing)

    def take_up(self, function: str) -> None:
        """A function the whole request set aside and that is not ready gets its next step."""
        if function in self.ready or self.outcome is not None:
            return
        key = _gate_key(EnumGenerationLevel.FUNCTION, function)
        lone = self.gate(EnumGenerationLevel.FUNCTION, function)
        if function not in self.bodies and lone.errors:
            if lone.tries < self.base.limits.max_tries_without_progress:
                self.ask_next(lone, function, set(lone.errors))
            else:
                self.stuck(lone, function, sorted(lone.errors)[0])
            return
        if function not in self.bodies:
            self.send_delegation(
                function,
                task_prompt(self.contract, function, self.bodies, records=self.records),
                ModelPendingCall(function=function, gate=key),
            )
            return
        failing = set(self.all_checks(function) - lone.passing)
        failing |= {TYPE_CHECK} & set(lone.errors)
        if not failing:
            self.passed(lone)
        elif lone.tries < self.base.limits.max_tries_without_progress:
            self.ask_next(lone, function, failing)
        else:
            self.stuck(lone, function, sorted(failing)[0])

    def after_rejected(self, gate: ModelGateState, failing: list[str]) -> None:
        """A rejected whole attempt, at any level: the next allowed step, or stuck and named."""
        function_level = gate.level is EnumGenerationLevel.FUNCTION
        if self.outcome is not None or (not function_level and self.pending):
            return
        if gate.tries < self.base.limits.max_tries_without_progress:
            if function_level:
                self.ask_next(gate, gate.item, set(failing))
                return
            if self.blamed(gate)[0]:
                self.repair_from_above(gate)
                return
        self.close(
            EnumRunOutcome.STUCK,
            level=gate.level,
            item=self.part_at_fault(gate),
            function=gate.item if function_level else "",
            test=failing[0],
            error=gate.errors.get(failing[0], ""),
        )

    def ask_next(self, gate: ModelGateState, function: str, failing: set[str]) -> None:
        # A failure with nothing new to say gives way to one that has not been asked out.
        open_checks = [t for t in failing if self.may_ask(gate, function, t)]
        test = choose_failing_test(sorted(open_checks or failing), gate.asked)
        gate = gate.model_copy(
            update={"asked": {**gate.asked, test: gate.asked.get(test, 0) + 1}}
        )
        self.ask_again(gate, function, self.named_check(function, test))

    # -- form ----------------------------------------------------------------

    def forbidden(self, function: str, body: str) -> str:
        return forbidden_construct(
            body, function, self.specs[function].calls, list(self.specs)
        )

    def present_errors(
        self, gate: ModelGateState, function: str, refused: dict[str, str]
    ) -> dict[str, str]:
        """A refused answer's error never replaces the error of the code still shown."""
        if gate.level is EnumGenerationLevel.FUNCTION and function not in self.bodies:
            return {**gate.errors, **refused}
        return {**refused, **gate.errors}

    def refuse_form(self, call: ModelPendingCall, body: str, reason: str) -> None:
        """A construct the contract forbids is a try, and no test runs on it."""
        level, item = call.gate.split(":", 1)
        gate = self.gate(EnumGenerationLevel(level), item)
        test = call.asked_check or choose_failing_test(
            [c.id for c in self.specs[call.function].done], gate.asked
        )
        gate = gate.model_copy(
            update={
                "tries": gate.tries + 1,
                "errors": self.present_errors(gate, call.function, {test: reason}),
                "failed_answers": (
                    *gate.failed_answers,
                    ModelFailedAnswer(body=body, error=reason, check_id=test),
                )[-2:],
            }
        )
        self.put_gate(gate)
        # A new refusal is a new message to the model; the refused body is never tested again.
        record = self.repairs.get(call.function) or ModelRepairRecord()
        self.repairs[call.function] = record.model_copy(update={"refused": reason})
        self.emissions.append(
            ModelGenerationVerdict(
                run_id=self.base.run_id,
                contract_hash=self.base.contract_hash,
                level=gate.level,
                item=gate.item,
                failed=(test,),
                tries=gate.tries,
            )
        )
        if gate.tries >= self.base.limits.max_tries_without_progress:
            self.stuck(gate, call.function, test)
            return
        # A level's own check is not one of the function's: the repair asks for it from where it was sent.
        if gate.level is EnumGenerationLevel.FUNCTION:
            self.ask_again(gate, call.function, self.named_check(call.function, test))

    def judge(self, call: ModelPendingCall, results: ModelTestRunCompleted) -> None:
        gate = self.gates.get(call.gate) or self.gate(
            EnumGenerationLevel(call.gate.split(":")[0]), call.gate.split(":", 1)[1]
        )
        # The type check is an obligation of its own, never one more passing test.
        judged = [r for r in results.results if r.check_id != TYPE_CHECK]
        type_error = next(
            (
                r.error or "refused"
                for r in results.results
                if r.check_id == TYPE_CHECK and not r.passed
            ),
            "",
        )
        failed_ids = {r.check_id for r in judged if not r.passed}
        # A case that both passes and fails counts as failed.
        after = frozenset(r.check_id for r in judged if r.passed) - failed_ids
        errors = {r.check_id: r.error for r in judged if not r.passed}
        required = {r.check_id for r in judged}
        if call.function:
            self.observe(call.function, results)
        if type_error and gate.level is EnumGenerationLevel.FUNCTION:
            errors[TYPE_CHECK] = type_error
        asked = call.asked_check or None
        kept = keeps_answer(gate.passing, after, asked, gate.seen) or (
            asked == TYPE_CHECK and not type_error and len(after) >= len(gate.passing)
        )
        # A helper repaired for this level passed its own boundary test: it stays, whatever else fails.
        at_boundary = gate.level is not EnumGenerationLevel.FUNCTION and any(
            o.gate == call.gate and o.check.returns_type is not None
            for o in self.origins.values()
        )
        first_of_level = (
            gate.level is not EnumGenerationLevel.FUNCTION
            and asked is None
            and not at_boundary
        )
        # A saved answer checked again is no new answer of a model.
        tries = 0 if kept or first_of_level else gate.tries + (not call.recheck)
        entry = f"{','.join(sorted(required))}#{','.join(sorted(errors))}"
        update: dict[str, object] = {
            "seen": gate.seen | {after},
            "tries": tries,
            # Equal verdicts that follow each other are one step of the history.
            "history": gate.history
            if gate.history[-1:] == (entry,)
            else (*gate.history, entry)[-3:],
            "blames": {r.check_id: r.detail for r in judged if not r.passed},
        }
        if kept or first_of_level:
            update |= {"passing": after, "errors": errors}
        else:
            shown = errors
            # The refused answer's type error says nothing of the code still shown.
            if call.function in self.bodies:
                shown = {k: v for k, v in errors.items() if k != TYPE_CHECK}
            update["errors"] = self.present_errors(gate, call.function, shown)
        failed_body = ""
        if gate.level is EnumGenerationLevel.FUNCTION:
            candidate = self.candidates.pop(call.function)
            if kept or (required <= after and not type_error):
                changed = self.bodies.get(call.function, candidate) != candidate
                self.bodies[call.function] = candidate
                if changed:
                    self.body_changed(call.function)
            else:
                failed_body = candidate
        elif not kept and asked is not None:
            for function, origin in list(self.origins.items()):
                if origin.gate == call.gate:
                    failed_body = self.bodies[function]
                    self.bodies[function] = origin.previous_body
                    self.body_changed(function)
                    # What the rejected body showed goes with it.
                    update |= {"blames": gate.blames, "errors": gate.errors}
        owner = asked if asked in errors else next(iter(sorted(errors)), "")
        if failed_body and gate.level is EnumGenerationLevel.FUNCTION and owner:
            self.keep_answer_of(call.function, owner, failed_body)
        if failed_body and not call.recheck:
            update["failed_answers"] = (
                *gate.failed_answers,
                ModelFailedAnswer(
                    body=failed_body, error=errors.get(owner, ""), check_id=owner
                ),
            )[-2:]
        # A level that had passed, was reopened by a repair and now fails.
        fell = (
            gate.level is not EnumGenerationLevel.FUNCTION
            and asked is None
            and not at_boundary
            and bool(gate.seen)
            and not gate.passing
            and not required <= after
        )
        if fell:
            update["asked"] = {**gate.asked, "fell": gate.asked.get("fell", 0) + 1}
        gate = gate.model_copy(update=update)
        self.put_gate(gate)
        self.emissions.append(
            ModelGenerationVerdict(
                run_id=self.base.run_id,
                contract_hash=self.base.contract_hash,
                level=gate.level,
                item=gate.item,
                passed=tuple(sorted(after)),
                failed=tuple(sorted(errors)),
                kept=kept,
                tries=tries,
            )
        )
        if gate.level is not EnumGenerationLevel.FUNCTION:
            for function in [f for f, o in self.origins.items() if o.gate == call.gate]:
                del self.origins[function]
        if (
            type_error
            and gate.level is not EnumGenerationLevel.FUNCTION
            and required <= after
        ):
            # Every function passed its own type check: no one function is at fault.
            self.close(
                EnumRunOutcome.UNASSIGNED,
                level=gate.level,
                item=gate.item,
                test=TYPE_CHECK,
                error=type_error,
            )
            return
        if gate.level is EnumGenerationLevel.WORKFLOW and not type_error:
            assert call.test_run is not None
            self.typed_artifact = _digest(call.test_run.type_sources[0])
        if required <= after and not type_error:
            self.passed(
                gate.model_copy(
                    update={"status": EnumGateStatus.PASSED, "passing": after}
                )
            )
        elif fell and gate.asked["fell"] >= self.base.limits.max_tries_without_progress:
            # Repairs that keep breaking each other's parts end here.
            test = sorted(errors)[0]
            function = next(c.function for c in self.level_checks(gate) if c.id == test)
            self.stuck(gate, function, test)
        elif gate.level is not EnumGenerationLevel.FUNCTION:
            if self.goes_in_circles(gate):
                self.start_whole(gate, "")
            else:
                self.repair_from_above(gate)
        else:
            failing = sorted(required - gate.passing) or sorted(errors)
            test = choose_failing_test(failing, gate.asked)
            if tries >= self.base.limits.max_tries_without_progress:
                self.stuck(gate, call.function, test)
                return
            if self.goes_in_circles(gate):
                self.start_whole(gate, call.function)
                return
            self.ask_next(gate, call.function, set(failing))

    def passed(self, gate: ModelGateState) -> None:
        self.put_gate(gate)
        # A wrong version already failed these before the first model call.
        self.proven |= {
            c.id
            for c in self.gate_checks(gate)
            if c.id in self.refuted and c.id in gate.passing
        }
        if self.unproven(gate):
            self.prove(gate)
        elif gate.level is EnumGenerationLevel.FUNCTION:
            self.ready.add(gate.item)
            self.join_when_ready()
        elif gate.level is EnumGenerationLevel.PART:
            self.join_when_ready()
        else:
            self.close(EnumRunOutcome.TESTS_PASSED)

    def all_checks(self, function: str) -> frozenset[str]:
        """Every check a ready function passed: its own and those sent down to it."""
        checks = (*self.specs[function].done, *self.added.get(function, ()))
        return frozenset(c.id for c in checks)

    def join_when_ready(self) -> None:
        """Test a joined level only when every function of it passed alone and every level below holds."""
        parts = self.contract.parts[: self.part_index + 1]
        names = [f.name for part in parts for f in part.functions]
        if not set(names) <= self.ready or self.pending:
            return
        # A row stored before checks were proven one by one has ready functions without proof.
        for name in names:
            lone = self.gate(EnumGenerationLevel.FUNCTION, name)
            if self.unproven(lone):
                self.ready.discard(name)
                self.passed(
                    lone.model_copy(
                        update={
                            "status": EnumGateStatus.PASSED,
                            "passing": self.all_checks(name),
                        }
                    )
                )
                return
        # A part is joined only after every part it calls into holds, whatever the listed order.
        holding = {part.name for part in parts if self.part_holds(part.name)}
        waits = self.part_waits()
        for part in parts:
            if part.name not in holding and waits[part.name] <= holding:
                self.test_level(EnumGenerationLevel.PART, part.name)
                return
        workflow = _gate_key(EnumGenerationLevel.WORKFLOW, _WORKFLOW)
        if workflow not in self.gates and self.part_index + 1 < len(
            self.contract.parts
        ):
            self.part_index += 1
            self.start_part()
            return
        self.test_level(EnumGenerationLevel.WORKFLOW)

    def part_holds(self, part: str) -> bool:
        gate = self.gate(EnumGenerationLevel.PART, part)
        checks = {c.id for c in self.level_checks(gate)}
        return (
            gate.status is EnumGateStatus.PASSED
            and checks <= gate.passing
            and not self.unproven(gate)
        )

    def part_waits(self) -> dict[str, frozenset[str]]:
        """The parts each part's functions and checks call into."""
        calls: dict[str, set[str]] = {}
        for part in self.contract.parts:
            used = {c.function for c in part.level.done}
            for function in part.functions:
                used |= self.callees(function.name)
            calls[part.name] = {self.part_of(name) for name in used} - {part.name}
        return waits_for(calls)

    def verdict_of_none(self, call: ModelPendingCall, reason: str) -> None:
        level, item = call.gate.split(":", 1)
        self.emissions.append(
            ModelGenerationVerdict(
                run_id=self.base.run_id,
                contract_hash=self.base.contract_hash,
                level=EnumGenerationLevel(level),
                item=item,
                tries=self.gate(EnumGenerationLevel(level), item).tries,
                unserved=reason,
            )
        )

    def give_up(
        self, call: ModelPendingCall, reason: str, *, ends_now: bool = False
    ) -> None:
        """Close the run over one call, naming every other call it cancels."""
        level, item = call.gate.split(":", 1)
        others = ", ".join(f"{c.gate} {k}" for k, c in sorted(self.pending.items()))
        self.close(
            EnumRunOutcome.UNSERVED,
            ends_now=ends_now,
            level=EnumGenerationLevel(level),
            item=item,
            function=call.function,
            error=f"{reason}; calls cancelled: {others}" if others else reason,
        )

    def send_again(self, call: ModelPendingCall, unserved_calls: int) -> None:
        again = call.model_copy(
            update={
                "unserved_calls": unserved_calls,
                "waiting_since": None,
                "sent_at": None,
            }
        )
        if call.delegation is not None:
            self.now = max(self.now, self.at or self.now)
            self.send_delegation(call.function, call.delegation.prompt, again)
        elif call.test_run is not None:
            correlation_id = self._next_id()
            request = call.test_run.model_copy(
                update={"correlation_id": correlation_id}
            )
            self.pending[str(correlation_id)] = again.model_copy(
                update={"test_run": request, "asked_at": self.at}
            )
            self.emissions.append(request)

    def unserved(self, call: ModelPendingCall, reason: str) -> None:
        self.verdict_of_none(call, reason)
        if call.earlier_run_id is not None:
            self.close(
                EnumRunOutcome.REFUSED,
                error=f"earlier run {call.earlier_run_id}: {reason}",
            )
            return
        if call.delegation is not None and self.budget_spent():
            return
        count = call.unserved_calls + 1
        if count >= self.base.limits.max_unserved_calls:
            self.give_up(call, reason)
            return
        self.send_again(call, count)

    def test_wait_over(self, call: ModelPendingCall, at: datetime | None) -> bool:
        """Whether a test command has had its whole wait, however often it was asked."""
        limit = self.base.limits.max_test_wait_seconds
        return bool(
            call.test_run is not None
            and call.first_asked_at
            and at
            and limit is not None
            and ran_out(call.first_asked_at, at, limit)
        )

    def missed(self, call: ModelPendingCall, at: datetime | None) -> bool:
        """Whether a call has no time left at ``at``, whatever any tick saw."""
        since = counts_from(call)
        limit = self.base.limits.max_call_wait_seconds
        return bool(since and at and ran_out(since, at, limit)) or self.test_wait_over(
            call, at
        )

    def ends_run(self, call: ModelPendingCall) -> bool:
        """Whether a call past its time closes the run instead of being asked again."""
        if call.test_run is not None:
            return self.test_wait_over(call, self.at)
        # A spent budget sends nothing again, so a silent model call is retired, not an end.
        if call.delegation is not None and self.budget_spent():
            return False
        return call.unserved_calls + 1 >= self.base.limits.max_unserved_calls

    def lapse(self, key: str, call: ModelPendingCall) -> None:
        """One call past its time. A silent test uses up no unanswered call."""
        if call.delegation is not None and key != self.answered:
            self.calls_without_usage += 1
        silent = f"no answer within {self.base.limits.max_call_wait_seconds} seconds"
        if call.test_run is None:
            self.unserved(call, silent)
        elif self.test_wait_over(call, self.at):
            whole = self.base.limits.max_test_wait_seconds
            reason = f"no answer from a test runner within {whole} seconds"
            self.verdict_of_none(call, reason)
            self.give_up(call, reason, ends_now=True)
        else:
            self.verdict_of_none(call, _REASKED_TEST)
            self.send_again(call, call.unserved_calls)

    def lapse_overdue(self) -> None:
        """Every call past its time at this step: an ending one alone and first, else all by key."""
        overdue = sorted(k for k, c in self.pending.items() if self.missed(c, self.at))
        ending = [k for k in overdue if self.ends_run(self.pending[k])]
        for key in ending[:1] or overdue:
            if self.outcome is not None:
                return
            self.lapse(key, self.pending.pop(key))

    def on_tick(self, now: datetime) -> None:
        """End the wait of the calls past the stored time; stamp those with no send time."""
        self.now = self.at = now
        self.stamp_first_asked()
        to_stamp = [k for k, c in self.pending.items() if counts_from(c) is None]
        self.lapse_overdue()
        for key in to_stamp:
            if key in self.pending:
                self.pending[key] = self.pending[key].model_copy(
                    update={"waiting_since": now}
                )

    def on_answer(self, call: ModelPendingCall, result: ModelDelegationResult) -> None:
        self.tokens_in += result.prompt_tokens or 0
        self.tokens_out += result.completion_tokens or 0
        # A refused answer (a quality veto too) is neither a try nor a kept answer.
        if result.failure_reason or not result.content.strip():
            self.unserved(
                call, result.failure_reason or "the call ended without an answer"
            )
            return
        self.tries += 1
        if call.function:
            record = self.repairs.get(call.function) or ModelRepairRecord()
            self.repairs[call.function] = record.model_copy(
                update={"model": result.model_used}
            )
        if call.whole:
            self.on_whole_answer(result.content)
            return
        body = extract_body(result.content, call.function)
        if reason := self.forbidden(call.function, body):
            self.refuse_form(call, body, reason)
            return
        self.candidates[call.function] = body
        self.test_function(call.function, call.asked_check)

    def report(self, call: ModelPendingCall, results: ModelTestRunCompleted) -> None:
        """The event of a verdict that judges no answer: imports, planted body or new lower test."""
        self.emissions.append(
            ModelGenerationVerdict(
                run_id=self.base.run_id,
                contract_hash=self.base.contract_hash,
                level=EnumGenerationLevel(call.gate.split(":")[0]),
                item=call.gate.split(":", 1)[1],
                passed=tuple(sorted(r.check_id for r in results.results if r.passed)),
                failed=tuple(
                    sorted(r.check_id for r in results.results if not r.passed)
                ),
            )
        )

    def retry_imports(
        self, call: ModelPendingCall, results: ModelTestRunCompleted
    ) -> bool:
        """Check bindings in the sent source. A concurrent verdict may already have added the same line."""
        request = call.test_run
        if not (
            request and request.type_sources and call.function and self.defining_modules
        ):
            return False
        unbound = unbound_names(request.type_sources[-1]) - self.frame_bindings()
        lines = missing_type_imports(
            results.results, self.defining_modules, unbound, call.import_retried
        )
        if not lines:
            return False
        self.added_imports = tuple(sorted(set(self.added_imports).union(lines)))
        self.contract = self.assembly_contract()
        self.report(call, results)
        self.test_function(
            call.function,
            call.asked_check,
            carried=call.carried,
            import_retried=True,
            recheck=call.recheck,
        )
        return True

    def frame_bindings(self) -> set[str]:
        return set(_bindings(self.base.frame_source))

    def on_tests(self, call: ModelPendingCall, results: ModelTestRunCompleted) -> None:
        unrun = results.unrun
        asked = sorted(call.test_run.check_ids) if call.test_run else []
        if not unrun and sorted(r.check_id for r in results.results) != asked:
            # A test left out or reported twice has not passed: the run of it is asked again.
            unrun = "the verdict does not cover exactly the tests asked for"
        unrun = unrun or self.unjudged_types(call, results)
        if unrun:
            self.unserved(call, unrun)
            return
        if call.frame:
            if self.refused_frame(results):
                return
            results = results.model_copy(
                update={
                    "results": tuple(
                        r for r in results.results if r.check_id != TYPE_CHECK
                    )
                }
            )
        if call.imports or call.proof or call.confirm or call.baseline:
            self.report(call, results)
        if call.whole:
            self.on_whole_tests(call, results)
        elif call.imports:
            self.on_imports(results)
        elif call.confirm:
            self.on_proof(call, results)
        elif call.proof:
            self.on_planted(call, results)
        elif call.baseline:
            self.on_baseline(call, results)
        elif not self.retry_imports(call, results):
            if call.carried:
                self.on_carried(call, results)
            else:
                self.judge(call, results)

    def on_baseline(
        self, call: ModelPendingCall, results: ModelTestRunCompleted
    ) -> None:
        """The new lower test must fail on the present code before a repair is asked for."""
        origin = self.origins[call.function]
        errors = {r.check_id: r.error for r in results.results if not r.passed}
        self.observe(call.function, results)
        above = self.gates[origin.gate]
        if origin.check.id in errors:
            lone = self.gate(EnumGenerationLevel.FUNCTION, call.function)
            lone = lone.model_copy(
                update={"errors": errors, "asked": {**lone.asked, origin.check.id: 1}}
            )
            self.ask_again(lone, call.function, origin.check)
            return
        del self.origins[call.function]
        self.added[call.function] = tuple(
            c for c in self.added[call.function] if c.id != origin.check.id
        )
        self.ready.add(call.function)
        above = above.model_copy(update={"tries": above.tries + 1})
        self.put_gate(above)
        self.repair_from_above(above)


_OPEN = "OPEN"
#: The runtime's sweeps leave a row in this state alone.
_CLOSED = "COMPLETED"

_Message = (
    ModelGenerationRunAdmitted
    | ModelGenerationAnswered
    | ModelGenerationUnanswered
    | ModelTestRunCompleted
    | ModelGenerationCheckDue
    | ModelGenerationTick
    | ModelGenerationStateReduced
    | ModelGenerationOpenRunsFound
    | ModelGenerationCallSent
    | ModelGenerationReplyArrived
)


def _clash(run_id: UUID, contract_hash: str, asked: ModelGenerationRunRequest) -> str:
    """Why this admission is not the run stored under its key, or an empty text for a repeat."""
    if asked.correlation_id != run_id:
        return f"the key of this run id is held by another run, {run_id}"
    if contract_hash and asked.contract.digest() != contract_hash:
        return (
            f"run {run_id} is stored with another contract, of digest {contract_hash}"
        )
    return ""


def _refusal(asked: ModelGenerationRunRequest, reason: str) -> ModelGenerationEnded:
    return ModelGenerationEnded(
        run_id=asked.correlation_id,
        contract_hash=asked.contract.digest(),
        continues_run_id=asked.continues_run_id,
        token_budget=asked.token_budget,
        outcome=EnumRunOutcome.REFUSED,
        error=reason,
    )


class _Unread(NamedTuple):
    """A stored run this code cannot read: what its envelope says, and why."""

    tenant_id: str
    closed: bool
    run: dict[str, object]
    reason: str


def _unread_reason(run: dict[str, object], error: ValidationError) -> str:
    """The version first: it says why the rest does not read."""
    version = run.get("state_version")
    if version is None:
        return "the stored state carries no version"
    if version != STATE_VERSION:
        return f"the stored state has version {version}, not {STATE_VERSION}"
    phase = run.get("phase")
    if phase not in (None, *EnumRunPhase):
        return f"the stored phase {phase!r} is not known"
    first = error.errors()[0]
    where = ".".join(str(part) for part in first["loc"])
    return f"the stored state cannot be read: {where}: {first['msg']}"


def _stored(key: str) -> ModelGenerationRow | _Unread | None:
    rows = CONTEXTVAR_STATE_IO_ROWS.get()
    if rows is None:
        raise RuntimeError("state_io rows are not bound for this dispatch")
    payload = rows.get(key, (None, 0))[0]
    if payload is None:
        return None
    try:
        return ModelGenerationRow.model_validate_json(payload)
    except ValidationError as exc:
        data = json.loads(payload)
        run = data.get("run")
        if not isinstance(run, dict):
            # No run to end: the list of open runs keeps what this code knows of it.
            known = ModelGenerationRow.model_fields
            return ModelGenerationRow.model_validate_json(
                json.dumps({k: v for k, v in data.items() if k in known})
            )
        return _Unread(
            tenant_id=str(data.get("tenant_id", "")),
            closed=data.get("state") == _CLOSED or run.get("outcome") is not None,
            run=run,
            reason=_unread_reason(run, exc),
        )


def _changed(before: ModelGenerationState | None, after: ModelGenerationState) -> bool:
    """A tick that stamps and ends nothing moves only the time seen, and is not stored."""
    return before is None or after != before.model_copy(
        update={"emitted_at": after.emitted_at}
    )


class HandlerFunctionGenerationReducer:
    """The reducer of one generation run: the pure rule, and its fold over the stored row."""

    def _transition(
        self, request: ModelGenerationReduceInput
    ) -> ModelGenerationReduceOutput:
        state, message = request.state, request.message
        if state is not None and state.outcome is None:
            reason = state.distrust()
            if not reason and state.limits.max_test_wait_seconds is None:
                reason = "the stored limits hold no longest wait for a test"
            if reason:
                return self._refuse_stored(state, reason)
            clash = _clashing_id(
                state.contract, state.added_checks, state.origins, state.pending
            )
            if clash is not None:
                return self._refuse_stored(
                    state, f"the stored check id {clash!r} does not name one check"
                )
        if isinstance(message, ModelGenerationRunRequest):
            return self._start(state, message, request.limits, request.arrived_at)
        if state is None or state.outcome is not None:
            return ModelGenerationReduceOutput(state=state, dropped="no open run")
        if isinstance(message, ModelRuntimeTick | ModelGenerationCheckDue):
            if message.now < state.emitted_at:
                return ModelGenerationReduceOutput(state=state, dropped="an old tick")
            if (
                isinstance(message, ModelGenerationCheckDue)
                and message.run_id != state.run_id
            ):
                return ModelGenerationReduceOutput(state=state, dropped="another run")
            waiting = _Run(state)
            waiting.on_tick(message.now)
            gates = [c.gate for c in state.pending.values()]
            waiting.refuse_silent_wait(gates[0] if gates else "workflow:workflow")
            return ModelGenerationReduceOutput(
                state=waiting.state(), emissions=tuple(waiting.emissions)
            )
        if isinstance(message, ModelGenerationCallSent):
            return self._sent(state, message)
        call = state.pending.get(str(message.correlation_id))
        if call is None:
            return ModelGenerationReduceOutput(state=state, dropped="not waited for")
        if isinstance(message, ModelTestRunCompleted):
            expected = call.test_run is not None
            if (
                not expected
                or message.run_id != state.run_id
                or message.contract_hash != state.contract_hash
            ):
                return ModelGenerationReduceOutput(
                    state=state, dropped="another contract or call"
                )
            assert call.test_run is not None
            if message.request_digest != call.test_run.digest():
                return ModelGenerationReduceOutput(
                    state=state, dropped="not the request that was sent"
                )
        elif isinstance(message, ModelGenerationEarlierRunFound):
            if (
                call.earlier_run_id != message.earlier_run_id
                or state.continues_run_id != message.earlier_run_id
                or state.run_id != message.run_id
            ):
                return ModelGenerationReduceOutput(
                    state=state, dropped="another earlier run"
                )
        elif call.delegation is None:
            return ModelGenerationReduceOutput(state=state, dropped="not a model call")
        run = _Run(state, request.arrived_at)
        key = str(message.correlation_id)
        call = run.pending[key]
        if run.missed(call, request.arrived_at):
            # Not taken as a reply: the call lapses with every other call past its time.
            if isinstance(message, ModelDelegationResult):
                run.tokens_in += message.prompt_tokens or 0
                run.tokens_out += message.completion_tokens or 0
                run.answered = str(message.correlation_id)
            run.lapse_overdue()
        else:
            del run.pending[key]
            if isinstance(message, ModelDelegationResult):
                run.on_answer(call, message)
            elif isinstance(message, ModelGenerationEarlierRunFound):
                run.on_earlier(message)
            else:
                run.on_tests(call, message)
        run.refuse_silent_wait(call.gate)
        return ModelGenerationReduceOutput(
            state=run.state(), emissions=tuple(run.emissions)
        )

    def _sent(
        self, state: ModelGenerationState, receipt: ModelGenerationCallSent
    ) -> ModelGenerationReduceOutput:
        """Keep the first send time of a call: a repeated receipt moves no deadline."""
        key = str(receipt.call_id)
        call = state.pending.get(key)
        if receipt.run_id != state.run_id or call is None or call.sent_at:
            return ModelGenerationReduceOutput(state=state, dropped="no call to time")
        run = _Run(state, receipt.sent_at)
        pending = {
            **run.pending,
            key: run.pending[key].model_copy(update={"sent_at": receipt.sent_at}),
        }
        return ModelGenerationReduceOutput(
            state=state.model_copy(update={"pending": pending})
        )

    def _refuse_stored(
        self, state: ModelGenerationState, reason: str
    ) -> ModelGenerationReduceOutput:
        """End a state that cannot be trusted, once: nothing is sent and nothing pending consumed."""
        waiting = ", ".join(sorted(state.pending)) or "none"
        closed = state.model_copy(
            update={
                "outcome": EnumRunOutcome.REFUSED,
                "phase": EnumRunPhase.CLOSED,
                "calls_without_usage": state.calls_without_usage
                + _Run(state).unanswered_models(),
            }
        )
        ended = _end_event(
            closed,
            error=f"{reason}; calls still pending and not consumed: {waiting}",
        )
        return ModelGenerationReduceOutput(state=closed, emissions=(ended,))

    def _start(
        self,
        state: ModelGenerationState | None,
        message: ModelGenerationRunRequest,
        limits: ModelFunctionGenerationOverlay | None,
        admitted_at: datetime | None,
    ) -> ModelGenerationReduceOutput:
        if state is not None:
            # The digest of a state this code does not trust is not comparable; its run id is.
            stored = "" if state.distrust() else state.contract_hash
            if reason := _clash(state.run_id, stored, message):
                return ModelGenerationReduceOutput(
                    state=state, emissions=(_refusal(message, reason),)
                )
            return ModelGenerationReduceOutput(
                state=state, dropped="run already started"
            )
        if limits is None:
            ended = _refusal(
                message, "the stored limits of the run are unread in the settings store"
            )
            return ModelGenerationReduceOutput(state=None, emissions=(ended,))
        contract_hash = message.contract.digest()
        run = _Run(
            ModelGenerationState(
                state_version=STATE_VERSION,
                phase=EnumRunPhase.CHECKING,
                run_id=message.correlation_id,
                contract=message.contract,
                contract_hash=contract_hash,
                emitted_at=message.emitted_at,
                limits=limits,
                frame_source=message.frame_source,
                continues_run_id=message.continues_run_id,
                token_budget=message.token_budget,
            ),
            admitted_at,
        )
        if gap := message.contract.call_without_value():
            run.close(
                EnumRunOutcome.REFUSED,
                level=EnumGenerationLevel.FUNCTION,
                item=gap[0],
                function=gap[0],
                error=gap[1],
            )
        elif (unpinned := refusal(message.contract, message.frame_source))[1]:
            run.close(
                EnumRunOutcome.REFUSED,
                level=EnumGenerationLevel.FUNCTION,
                item=unpinned[0] or _FRAME,
                function=unpinned[0],
                error=unpinned[1],
            )
        elif message.continues_run_id is not None:
            if job_key_of(message.continues_run_id) == job_key_of(
                message.correlation_id
            ):
                run.close(
                    EnumRunOutcome.REFUSED,
                    error=f"earlier run {message.continues_run_id} must have a different key",
                )
            else:
                run.read_earlier(message.continues_run_id)
        else:
            run.begin_checks()
        return ModelGenerationReduceOutput(
            state=run.state(), emissions=tuple(run.emissions)
        )

    def handle(
        self, request: ModelGenerationReduceInput | _Message
    ) -> (
        ModelGenerationReduceOutput
        | ModelGenerationStateReduced
        | list[ModelGenerationCheckDue | ModelGenerationPageDue]
        | list[ModelGenerationStateReduced | ModelGenerationEarlierRunDue]
        | None
    ):
        """A state and message give the rule's output; a bus message is applied to its stored row."""
        if isinstance(request, ModelGenerationReduceInput):
            return self._transition(request)
        row = _stored(request.job_key)
        if isinstance(row, _Unread):
            return self._end_unread(row, request)
        if isinstance(request, ModelGenerationTick):
            due: list[ModelGenerationCheckDue | ModelGenerationPageDue] = [
                *(
                    GenerationCheckDue(run_id=run_id, now=request.now)
                    for run_id in (row.open_runs if row else ())
                ),
                GenerationPageDue(after=row.page_after if row else ""),
            ]
            return due
        if isinstance(request, ModelGenerationOpenRunsFound):
            self._list_found(row, request)
            return None
        if isinstance(request, ModelGenerationStateReduced):
            self._list_run(row, request.run_id, request.open)
            return None
        if row and row.refused and isinstance(request, ModelGenerationRunAdmitted):
            # Its end is told: the same answer again, and nothing starts under this run id.
            asked = request.request
            reason = _clash(row.refused.run_id, row.refused.contract_hash, asked)
            ended = _refusal(asked, reason) if reason else row.refused
            return GenerationStateReduced(
                run_id=ended.run_id, open=False, emissions=(ended,)
            )
        if row is not None and row.unread_run:
            # Ended once already; a tick only takes it off the list of open runs.
            if isinstance(request, ModelGenerationCheckDue):
                return GenerationStateReduced(run_id=request.run_id, open=False)
            if isinstance(request, ModelGenerationRunAdmitted):
                return self._refuse_other(json.loads(row.unread_run), request)
            return None
        return self._fold(row, request)

    def _refuse_other(
        self, run: dict[str, object], request: ModelGenerationRunAdmitted
    ) -> ModelGenerationStateReduced | None:
        """Refuse an admission that is not the stored run; None for a repeat of it."""
        # The digest of a run this code cannot read is not comparable; its id is.
        reason = _clash(UUID(str(run["run_id"])), "", request.request)
        if not reason:
            return None
        ended = _refusal(request.request, reason)
        return GenerationStateReduced(
            run_id=ended.run_id, open=False, emissions=(ended,)
        )

    def _end_unread(
        self, row: _Unread, request: _Message
    ) -> ModelGenerationStateReduced | None:
        """End a stored run that cannot be read, once: nothing is sent and nothing consumed."""
        run = row.run
        if isinstance(request, ModelGenerationRunAdmitted) and (
            other := self._refuse_other(run, request)
        ):
            return other
        run_id = UUID(str(run["run_id"]))
        if row.closed:
            if isinstance(request, ModelGenerationCheckDue):
                return GenerationStateReduced(run_id=run_id, open=False)
            return None
        pending = run.get("pending")
        waiting = ", ".join(sorted(pending)) if isinstance(pending, dict) else ""
        counted = ("tries", "tokens_in", "tokens_out")
        ended = ModelGenerationEnded.model_validate(
            {
                "run_id": run_id,
                "contract_hash": str(run.get("contract_hash", "")),
                "outcome": EnumRunOutcome.REFUSED,
                "error": (
                    f"{row.reason}; calls still pending and not consumed: "
                    f"{waiting or 'none'}"
                ),
                **{k: run[k] for k in counted if isinstance(run.get(k), int)},
            }
        )
        stage_row(
            ModelGenerationRow(
                job_key=job_key_of(run_id),
                tenant_id=row.tenant_id,
                state=_CLOSED,
                unread_run=json.dumps(run),
            )
        )
        return GenerationStateReduced(run_id=run_id, open=False, emissions=(ended,))

    def _list_run(
        self, row: ModelGenerationRow | None, run_id: UUID, is_open: bool
    ) -> None:
        listed = set(row.open_runs) if row else set()
        wanted = listed | {run_id} if is_open else listed - {run_id}
        if wanted != listed:
            stage_row(
                ModelGenerationRow(
                    job_key=OPEN_RUNS_KEY,
                    state=_CLOSED,
                    open_runs=tuple(sorted(wanted)),
                    page_after=row.page_after if row else "",
                )
            )

    def _list_found(
        self, row: ModelGenerationRow | None, found: ModelGenerationOpenRunsFound
    ) -> None:
        """List the open runs a page holds, and keep where the next page starts.

        A run that ended since the page was read is listed for one more tick, whose check-due finds it
        closed and takes it off; its state is not touched.
        """
        listed = set(row.open_runs) if row else set()
        position = row.page_after if row else ""
        wanted = listed | set(found.run_ids)
        if found.unread or (wanted == listed and found.next_after == position):
            return
        stage_row(
            ModelGenerationRow(
                job_key=OPEN_RUNS_KEY,
                state=_CLOSED,
                open_runs=tuple(sorted(wanted)),
                page_after=found.next_after,
            )
        )

    def _fold(
        self,
        row: ModelGenerationRow | None,
        request: ModelGenerationRunAdmitted
        | ModelGenerationAnswered
        | ModelGenerationUnanswered
        | ModelTestRunCompleted
        | ModelGenerationCheckDue
        | ModelGenerationCallSent
        | ModelGenerationReplyArrived,
    ) -> (
        ModelGenerationStateReduced
        | list[ModelGenerationStateReduced | ModelGenerationEarlierRunDue]
        | None
    ):
        before = row.run if row else None
        limits = arrived_at = None
        message: (
            ModelGenerationRunRequest
            | ModelGenerationEarlierRunFound
            | ModelGenerationAnswered
            | ModelGenerationUnanswered
            | ModelTestRunCompleted
            | ModelGenerationCheckDue
            | ModelGenerationCallSent
        )
        if isinstance(request, ModelGenerationRunAdmitted):
            message, limits = request.request, request.limits
            arrived_at = request.admitted_at
        elif isinstance(request, ModelGenerationReplyArrived):
            message, arrived_at = request.reply, request.arrived_at
        else:
            message = request
        out = self._transition(
            ModelGenerationReduceInput(
                state=before, message=message, limits=limits, arrived_at=arrived_at
            )
        )
        after = out.state
        if (
            isinstance(request, ModelGenerationCheckDue)
            and out.dropped
            and (before is None or before.outcome is not None)
        ):
            # The list still names a run that has ended: take it off.
            return GenerationStateReduced(run_id=request.run_id, open=False)
        if after is not None and not out.dropped and _changed(before, after):
            stage_row(
                ModelGenerationRow(
                    job_key=request.job_key,
                    state=_OPEN if after.outcome is None else _CLOSED,
                    run=after,
                )
            )
        if after is None and isinstance(request, ModelGenerationRunAdmitted):
            # A run refused before it has a state: its end is kept before it is told.
            for ended in out.emissions:
                if isinstance(ended, ModelGenerationEnded):
                    stage_row(
                        ModelGenerationRow(
                            job_key=request.job_key, state=_CLOSED, refused=ended
                        )
                    )
        if not out.emissions:
            return None
        # An admission is answered under its own run id, which a refused one does not share with the row.
        if isinstance(request, ModelGenerationRunAdmitted):
            run_id = request.request.correlation_id
        elif after is not None:
            run_id = after.run_id
        else:
            return None
        state_event = GenerationStateReduced(
            run_id=run_id,
            open=after is not None and after.outcome is None and after.run_id == run_id,
            emissions=tuple(
                e
                for e in out.emissions
                if not isinstance(e, ModelGenerationEarlierRunDue)
            ),
        )
        for emission in out.emissions:
            if isinstance(emission, ModelGenerationEarlierRunDue):
                return [state_event, emission]
        return state_event


__all__ = [
    "FORBIDDEN_STATEMENTS",
    "HandlerFunctionGenerationReducer",
    "StateIoCodec",
    "choose_blame",
    "choose_failing_test",
    "extract_bodies",
    "extract_body",
    "forbidden_construct",
    "function_source",
    "header",
    "import_checks",
    "import_test_source",
    "keeps_answer",
    "level_test_source",
    "lone_module_source",
    "module_source",
    "one_test",
    "oscillates",
    "proven_by",
    "ran_out",
    "reaching",
    "refused_calls",
    "restrictions",
    "sent_code",
    "stage_row",
    "stand_in",
    "task_prompt",
    "type_source",
    "waits_for",
    "whole_prompt",
]
