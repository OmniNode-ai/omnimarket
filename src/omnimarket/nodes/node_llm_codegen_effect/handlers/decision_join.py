# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Join a model's decision function into the module the program wrote (OMN-28368).

The answer may define ``decide``, helper functions whose names start with one underscore and imports of the
standard library. Anything else is refused by name. The joined text is then checked for names nothing defines,
with the repository's linter, for that one rule only. The joined text is put in the formatter's form.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys

from omnimarket.models.model_codegen_spec import ModelDecisionFrame

_DECISION = "decide"
_UNDEFINED_NAME_RULE = "F821"


def _reserved_names(frame: ModelDecisionFrame) -> frozenset[str]:
    """The names the program's own module binds."""
    names = {"BaseModel", _DECISION, *frame.row_models}
    for node in ast.parse(frame.handler_imports + frame.handler_class).body:
        if isinstance(node, ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.ImportFrom) and node.level:
            names.update(alias.name for alias in node.names)
    return frozenset(names)


def _import_refusals(
    node: ast.Import | ast.ImportFrom, reserved: frozenset[str]
) -> list[str]:
    """Why an import, at any depth, is refused."""
    if isinstance(node, ast.ImportFrom):
        module = "." * node.level + (node.module or "")
        if node.level:
            return [f"answer imports '{module}', not the standard library"]
        modules = [module]
    else:
        modules = [alias.name for alias in node.names]
    refusals = [
        f"answer imports '{module}', not the standard library"
        for module in modules
        if module.partition(".")[0] not in sys.stdlib_module_names
    ]
    for alias in node.names:
        if alias.name == "*":
            refusals.append(f"answer imports every name of '{modules[0]}'")
        bound = alias.asname or alias.name.partition(".")[0]
        if bound in reserved:
            refusals.append(f"answer imports over the name '{bound}'")
    return refusals


def _same_signature(node: ast.FunctionDef, signature: str) -> bool:
    expected = ast.parse(f"{signature} ...").body[0]
    assert isinstance(expected, ast.FunctionDef)
    return (
        ast.dump(node.args) == ast.dump(expected.args)
        and node.returns is not None
        and expected.returns is not None
        and ast.dump(node.returns) == ast.dump(expected.returns)
        and not node.decorator_list
        and not node.type_params
    )


def _is_helper_name(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__")


def _statement_name(node: ast.stmt) -> str:
    """How a refusal names a top-level statement the answer may not hold."""
    if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
        return f"'{node.name}'"
    targets: list[ast.expr] = []
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, ast.AnnAssign | ast.AugAssign):
        targets = [node.target]
    if targets:
        return ", ".join(f"'{ast.unparse(target)}'" for target in targets)
    return f"the statement at line {node.lineno}"


def read_answer(
    frame: ModelDecisionFrame, answer: str
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Split an answer into ``(imports, functions, refusals)``."""
    try:
        tree = ast.parse(answer)
    except SyntaxError as error:
        return (), (), (f"answer does not parse: {error.msg} at line {error.lineno}",)
    reserved = _reserved_names(frame)
    refusals: list[str] = []
    imports: list[str] = []
    functions: list[str] = []
    defined: set[str] = set()
    for index, node in enumerate(tree.body):
        if isinstance(node, ast.Import | ast.ImportFrom):
            # Judged below with every other import of the tree.
            if not (isinstance(node, ast.ImportFrom) and node.module == "__future__"):
                imports.append(ast.unparse(node))
        elif (
            index == 0
            and isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
        ):
            continue
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and (
            node.name == _DECISION or _is_helper_name(node.name)
        ):
            if node.name in defined:
                refusals.append(f"answer defines '{node.name}' twice")
            elif node.name == _DECISION and not (
                isinstance(node, ast.FunctionDef)
                and _same_signature(node, frame.decide_signature)
            ):
                refusals.append(
                    f"answer changes the signature of '{_DECISION}': it must be "
                    f"'{frame.decide_signature}'"
                )
            defined.add(node.name)
            functions.append(ast.unparse(node))
        else:
            refusals.append(f"answer adds {_statement_name(node)}")
    if _DECISION not in defined:
        refusals.append(f"answer defines no '{_DECISION}' function")
    for child in ast.walk(tree):
        if isinstance(child, ast.Import | ast.ImportFrom):
            refusals.extend(_import_refusals(child, reserved))
        elif isinstance(child, ast.Global | ast.Nonlocal):
            refusals.extend(f"answer rebinds the name '{name}'" for name in child.names)
    if refusals:
        return (), (), tuple(refusals)
    return tuple(imports), tuple(functions), ()


def _formatted(source: str) -> tuple[str, str]:
    """Format the module text, fixing imports, pyupgrade and C4 issues first.

    A linter that cannot run is a finding too: the joined text is never
    accepted unchecked.
    """
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--fix",
            "--select=I,UP,C4",
            "--isolated",
            "--no-cache",
            "--target-version=py312",
            "--stdin-filename=handler.py",
            "-",
        ],
        input=source,
        capture_output=True,
        text=True,
        check=False,
    )
    # Exit 0 or 1: the check ran; anything else: the linter did not run.
    if completed.returncode not in (0, 1):
        return (
            "",
            "ruff check could not run: "
            f"exit {completed.returncode}: {completed.stderr.strip()[-300:]}",
        )
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "format",
            "--line-length=88",
            "--isolated",
            "--no-cache",
            "--target-version=py312",
            "--stdin-filename=handler.py",
            "-",
        ],
        input=completed.stdout,
        capture_output=True,
        text=True,
        check=False,
    )
    # Exit 0: the format ran; anything else: the linter did not run.
    if completed.returncode != 0:
        return (
            "",
            "ruff format could not run: "
            f"exit {completed.returncode}: {completed.stderr.strip()[-300:]}",
        )
    return (completed.stdout, "")


def _with_row_imports(
    frame: ModelDecisionFrame, models_import: str, functions: tuple[str, ...]
) -> str:
    """Add to the models import each row model the answer's functions name."""
    used = {
        node.id
        for function in functions
        for node in ast.walk(ast.parse(function))
        if isinstance(node, ast.Name)
    }
    rows = [name for name in frame.row_models if name in used]
    if not rows:
        return models_import
    return f"{models_import.rstrip()}, {', '.join(rows)}\n"


def join_answer(frame: ModelDecisionFrame, answer: str) -> tuple[str, tuple[str, ...]]:
    """The handler module with the answer joined in, or why it is refused."""
    imports, functions, refusals = read_answer(frame, answer)
    if refusals:
        return "", refusals
    future, _, models_import = frame.handler_imports.partition("\n\n")
    head = [future, ""]
    if imports:
        head += [*imports, ""]
    head.append(_with_row_imports(frame, models_import, functions))
    body = "\n\n\n".join((frame.handler_class.rstrip("\n"), *functions))
    # ``ast.unparse`` writes a form the repository's lint and format refuse.
    source, finding = _formatted("\n".join(head) + "\n\n" + body + "\n")
    return source, (finding,) if finding else ()


def undefined_names(source: str) -> tuple[str, ...]:
    """Each name the module uses and nothing defines, with its line.

    A linter that cannot run is a finding too: the joined text is never
    accepted unchecked.
    """
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--isolated",
            "--no-cache",
            f"--select={_UNDEFINED_NAME_RULE}",
            "--output-format=json",
            "--stdin-filename=handler.py",
            "-",
        ],
        input=source,
        capture_output=True,
        text=True,
        check=False,
    )
    # Exit 0: clean; 1: findings on stdout; anything else: the linter did not run.
    if completed.returncode == 0:
        return ()
    if completed.returncode != 1:
        return (
            "undefined-name check could not run: "
            f"exit {completed.returncode}: {completed.stderr.strip()[-300:]}",
        )
    return tuple(
        f"{item['message']} at line {item['location']['row']} of the handler module"
        for item in json.loads(completed.stdout)
    )


__all__ = ["join_answer", "read_answer", "undefined_names"]
