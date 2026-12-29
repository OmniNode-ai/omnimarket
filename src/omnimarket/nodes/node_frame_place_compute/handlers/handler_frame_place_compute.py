# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_frame_place_compute."""

from __future__ import annotations

import ast
import builtins
import hashlib
import io
import json
import re
import textwrap
import tokenize

from omnimarket.codegen.models import ModelGeneratedFile
from omnimarket.handlers.python_names import (
    bound_and_read,
)
from omnimarket.nodes.node_frame_place_compute.models.model_frame_place_compute import (
    EnumPlaceOperation,
    EnumPlaceRefusal,
    ModelFramePlaceComputeRequest,
    ModelFramePlaceComputeResult,
    ModelPlaceAnswer,
    ModelPlaceFile,
    ModelPlaceImport,
    ModelPlaceLines,
    ModelPlaceOperation,
    ModelPlaceRange,
    ModelPlaceRefusal,
    ModelPlaceText,
)


class HandlerFramePlaceCompute:
    """Handler of the node."""

    def handle(
        self,
        request: ModelFramePlaceComputeRequest,
    ) -> ModelFramePlaceComputeResult:
        return place(
            files=request.files,
            answers=request.answers,
            placements=request.placements,
        )


def request_refusal(
    files: tuple[ModelPlaceFile, ...],
    answers: tuple[ModelPlaceAnswer, ...],
) -> ModelPlaceRefusal | None:
    for entry in files:
        path = entry.file.relative_path
        if (
            "\\" in path
            or not (path.startswith("src/") or path.startswith("tests/"))
            or any(segment in ("", ".", "..") for segment in path.split("/"))
        ):
            return ModelPlaceRefusal(
                reason=EnumPlaceRefusal.PATH_OUTSIDE_TREE,
                path=path,
                name="",
            )
    seen_paths: set[str] = set()
    for entry in files:
        path = entry.file.relative_path
        if path in seen_paths:
            return ModelPlaceRefusal(
                reason=EnumPlaceRefusal.PATH_NAMED_TWICE,
                path=path,
                name="",
            )
        seen_paths.add(path)
    for entry in files:
        if (
            hashlib.sha256(entry.file.content.encode("utf-8")).hexdigest()
            != entry.sha256
        ):
            return ModelPlaceRefusal(
                reason=EnumPlaceRefusal.FILE_DIGEST_MISMATCH,
                path=entry.file.relative_path,
                name="",
            )
    seen_ids: set[str] = set()
    for answer in answers:
        if answer.answer_id in seen_ids:
            return ModelPlaceRefusal(
                reason=EnumPlaceRefusal.ANSWER_NAMED_TWICE,
                path="",
                name=answer.answer_id,
            )
        seen_ids.add(answer.answer_id)
    for answer in answers:
        if hashlib.sha256(answer.text.encode("utf-8")).hexdigest() != answer.sha256:
            return ModelPlaceRefusal(
                reason=EnumPlaceRefusal.ANSWER_DIGEST_MISMATCH,
                path="",
                name=answer.answer_id,
            )
    return None


def definition_lines(
    source: str,
    name: str,
) -> ModelPlaceLines:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return ModelPlaceLines(first=0, last=0, count=0)
    matches: list[ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef] = []
    for node in tree.body:
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and node.name == name
        ):
            matches.append(node)
    if len(matches) != 1:
        return ModelPlaceLines(first=0, last=0, count=len(matches))
    node = matches[0]
    first = node.decorator_list[0].lineno if node.decorator_list else node.lineno
    last = node.end_lineno if node.end_lineno is not None else node.lineno
    return ModelPlaceLines(first=first, last=last, count=1)


def open_body_lines(
    source: str,
    name: str,
) -> ModelPlaceLines:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return ModelPlaceLines(first=0, last=0, count=0)
    node: ast.FunctionDef | ast.AsyncFunctionDef | None = None
    for stmt in tree.body:
        if (
            isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
            and stmt.name == name
        ):
            node = stmt
            break
    if node is None:
        return ModelPlaceLines(first=0, last=0, count=0)
    body = list(node.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    if not body:
        return ModelPlaceLines(first=0, last=0, count=0)
    first = body[0].lineno
    last = body[-1].end_lineno if body[-1].end_lineno is not None else body[-1].lineno
    count = 0
    if len(body) == 1 and body[0].lineno > node.lineno:
        stmt = body[0]
        if (
            isinstance(stmt, ast.Raise)
            and stmt.exc is not None
            and isinstance(stmt.exc, ast.Name)
            and stmt.exc.id == "NotImplementedError"
            and stmt.cause is None
        ):
            lines = source.splitlines()
            if 1 <= stmt.lineno <= len(lines) and lines[
                stmt.lineno - 1
            ].lstrip().startswith("raise"):
                count = 1
    return ModelPlaceLines(first=first, last=last, count=count)


def signature_differs(
    source: str,
    name: str,
    answer: str,
) -> bool:
    def _find(code: str) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
        try:
            tree = ast.parse(code)
        except (SyntaxError, ValueError, MemoryError, RecursionError):
            return []
        found: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
        for node in tree.body:
            if (
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name == name
            ):
                found.append(node)
        return found

    def _dump(node: ast.AST | None) -> str | None:
        if node is None:
            return None
        return ast.dump(node, include_attributes=False)

    def _arg_signature(arg: ast.arg | None) -> tuple[str, str | None] | None:
        if arg is None:
            return None
        return (arg.arg, _dump(arg.annotation))

    source_defs = _find(source)
    answer_defs = _find(answer)
    if len(source_defs) != 1 or len(answer_defs) != 1:
        return True
    src = source_defs[0]
    ans = answer_defs[0]
    if isinstance(src, ast.AsyncFunctionDef) != isinstance(ans, ast.AsyncFunctionDef):
        return True
    if [_dump(d) for d in src.decorator_list] != [_dump(d) for d in ans.decorator_list]:
        return True
    if [_dump(t) for t in getattr(src, "type_params", [])] != [
        _dump(t) for t in getattr(ans, "type_params", [])
    ]:
        return True
    if [_arg_signature(a) for a in src.args.posonlyargs] != [
        _arg_signature(a) for a in ans.args.posonlyargs
    ]:
        return True
    if [_arg_signature(a) for a in src.args.args] != [
        _arg_signature(a) for a in ans.args.args
    ]:
        return True
    if _arg_signature(src.args.vararg) != _arg_signature(ans.args.vararg):
        return True
    if [_arg_signature(a) for a in src.args.kwonlyargs] != [
        _arg_signature(a) for a in ans.args.kwonlyargs
    ]:
        return True
    if [_dump(d) for d in src.args.kw_defaults] != [
        _dump(d) for d in ans.args.kw_defaults
    ]:
        return True
    if _arg_signature(src.args.kwarg) != _arg_signature(ans.args.kwarg):
        return True
    if [_dump(d) for d in src.args.defaults] != [_dump(d) for d in ans.args.defaults]:
        return True
    if _dump(src.returns) != _dump(ans.returns):
        return True
    return False


def answer_statements(
    answer: str,
    name: str,
) -> ModelPlaceText:
    lines = answer.splitlines()
    non_blank = [i for i, line in enumerate(lines) if line.strip()]
    if non_blank:
        first_idx = non_blank[0]
        last_idx = non_blank[-1]
        if (
            lines[first_idx].strip().startswith("```")
            and lines[last_idx].strip() == "```"
            and last_idx > first_idx
        ):
            code = "\n".join(lines[first_idx + 1 : last_idx])
        else:
            code = answer
    else:
        code = answer
    code = textwrap.dedent(code)
    if not code.strip():
        return ModelPlaceText(
            text="",
            refusal=ModelPlaceRefusal(
                reason=EnumPlaceRefusal.ANSWER_NOT_ONE_FUNCTION,
                path="",
                name=name,
            ),
        )
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return ModelPlaceText(
            text="",
            refusal=ModelPlaceRefusal(
                reason=EnumPlaceRefusal.ANSWER_NOT_ONE_FUNCTION,
                path="",
                name=name,
            ),
        )
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "*":
                    return ModelPlaceText(
                        text="",
                        refusal=ModelPlaceRefusal(
                            reason=EnumPlaceRefusal.WILDCARD_IMPORT,
                            path="",
                            name=name,
                        ),
                    )
    if len(tree.body) != 1 or not isinstance(
        tree.body[0], (ast.FunctionDef, ast.AsyncFunctionDef)
    ):
        return ModelPlaceText(
            text="",
            refusal=ModelPlaceRefusal(
                reason=EnumPlaceRefusal.ANSWER_NOT_ONE_FUNCTION,
                path="",
                name=name,
            ),
        )
    func = tree.body[0]
    if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return ModelPlaceText(
            text="",
            refusal=ModelPlaceRefusal(
                reason=EnumPlaceRefusal.ANSWER_NOT_ONE_FUNCTION,
                path="",
                name=name,
            ),
        )
    if func.name != name or not func.body:
        return ModelPlaceText(
            text="",
            refusal=ModelPlaceRefusal(
                reason=EnumPlaceRefusal.ANSWER_NOT_ONE_FUNCTION,
                path="",
                name=name,
            ),
        )
    code_lines = code.splitlines()
    header_end = func.lineno
    depth = 0
    for idx in range(func.lineno - 1, len(code_lines)):
        line = code_lines[idx]
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        depth += line.count("(") + line.count("[") + line.count("{")
        depth -= line.count(")") + line.count("]") + line.count("}")
        if depth <= 0 and ":" in line:
            header_end = idx + 1
            break
    if func.body[0].lineno == header_end:
        return ModelPlaceText(
            text="",
            refusal=ModelPlaceRefusal(
                reason=EnumPlaceRefusal.ANSWER_NOT_ONE_FUNCTION,
                path="",
                name=name,
            ),
        )
    body = list(func.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    if len(body) == 1 and isinstance(body[0], ast.Raise):
        exc = body[0].exc
        if (
            isinstance(exc, ast.Name)
            and exc.id == "NotImplementedError"
            and body[0].cause is None
        ):
            return ModelPlaceText(
                text="",
                refusal=ModelPlaceRefusal(
                    reason=EnumPlaceRefusal.ANSWER_STILL_OPEN,
                    path="",
                    name=name,
                ),
            )
    return ModelPlaceText(text=code, refusal=None)


def lines_replaced(
    source: str,
    first: int,
    last: int,
    text: str,
) -> str:
    def split_lines(value: str) -> list[str]:
        parts: list[str] = []
        start = 0
        index = 0
        while index < len(value):
            char = value[index]
            if char == "\r" and index + 1 < len(value) and value[index + 1] == "\n":
                parts.append(value[start : index + 2])
                index += 2
                start = index
            elif char == "\n":
                parts.append(value[start : index + 1])
                index += 1
                start = index
            else:
                index += 1
        if start < len(value):
            parts.append(value[start:])
        return parts

    source_lines = split_lines(source)
    ending = "\n"
    for line in source_lines:
        if line.endswith("\r\n"):
            ending = "\r\n"
            break
        if line.endswith("\n"):
            ending = "\n"
            break

    text_lines: list[str] = []
    for line in split_lines(text):
        if line.endswith("\r\n") or line.endswith("\n"):
            text_lines.append(line[:-2] if line.endswith("\r\n") else line[:-1])
        else:
            text_lines.append(line)

    prefix = "".join(source_lines[: first - 1])
    suffix = "".join(source_lines[last:])

    if not text_lines:
        return prefix + suffix

    no_final_ending = (
        last >= first
        and last >= 1
        and last == len(source_lines)
        and source_lines
        and not source_lines[-1].endswith("\n")
    )
    new_block = ending.join(text_lines)
    if not no_final_ending:
        new_block += ending
    return prefix + new_block + suffix


def body_indented(
    source: str,
    name: str,
    code: str,
) -> str:
    _src_lines = source.splitlines()
    _info = open_body_lines(source, name)
    _target = ""
    if 1 <= _info.first <= len(_src_lines):
        _line = _src_lines[_info.first - 1]
        _target = _line[: len(_line) - len(_line.lstrip(" \t"))]

    _tree = ast.parse(code)
    _func: ast.FunctionDef | ast.AsyncFunctionDef | None = None
    for _node in _tree.body:
        if (
            isinstance(_node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and _node.name == name
        ):
            _func = _node
            break
    if _func is None:
        return ""
    if not _func.body:
        return ""

    _code_lines = code.splitlines()

    def _is_docstring(_stmt: ast.stmt) -> bool:
        return (
            isinstance(_stmt, ast.Expr)
            and isinstance(_stmt.value, ast.Constant)
            and isinstance(_stmt.value.value, str)
        )

    _start_line = 0
    if _is_docstring(_func.body[0]):
        _start_line = _func.body[0].end_lineno or _func.body[0].lineno
    else:
        try:
            _tokens = list(tokenize.generate_tokens(io.StringIO(code).readline))
            _seen_def = False
            for _tok in _tokens:
                if _seen_def and _tok.type == tokenize.NEWLINE:
                    _start_line = _tok.start[0]
                    break
                if _tok.type == tokenize.NAME and _tok.string in ("def", "async"):
                    _seen_def = True
        except Exception:
            _start_line = _func.body[0].lineno - 1
        if _start_line <= 0:
            _start_line = _func.body[0].lineno - 1

    _end_line = _func.body[-1].end_lineno or _func.body[-1].lineno

    _string_lines: set[int] = set()
    try:
        _toks = list(tokenize.generate_tokens(io.StringIO(code).readline))
        _i = 0
        while _i < len(_toks):
            _tok = _toks[_i]
            if _tok.type == tokenize.STRING:
                for _ln in range(_tok.start[0] + 1, _tok.end[0] + 1):
                    _string_lines.add(_ln)
            elif _tok.type == getattr(tokenize, "FSTRING_START", -1):
                _open_strings = 1
                _j = _i + 1
                while _j < len(_toks) and _open_strings > 0:
                    if _toks[_j].type == getattr(tokenize, "FSTRING_START", -1):
                        _open_strings += 1
                    elif _toks[_j].type == getattr(tokenize, "FSTRING_END", -1):
                        _open_strings -= 1
                    _j += 1
                _end_tok = _toks[_j - 1] if _j > _i + 1 else _tok
                for _ln in range(_tok.start[0] + 1, _end_tok.end[0] + 1):
                    _string_lines.add(_ln)
                _i = _j
                continue
            _i += 1
    except Exception:
        _string_lines = set()

    _raw: list[tuple[int, str]] = []
    for _ln in range(_start_line + 1, _end_line + 1):
        if 1 <= _ln <= len(_code_lines):
            _raw.append((_ln, _code_lines[_ln - 1]))

    while _raw and _raw[0][1].strip() == "":
        _raw.pop(0)

    _base = ""
    for _ln, _text in _raw:
        if _text.strip() != "":
            _base = _text[: len(_text) - len(_text.lstrip(" \t"))]
            break

    _out: list[str] = []
    for _ln, _text in _raw:
        if _text.strip() == "":
            _out.append("")
        elif _ln in _string_lines:
            _out.append(_text)
        elif _base and _text.startswith(_base):
            _out.append(_target + _text[len(_base) :])
        else:
            _out.append(_target + _text.lstrip(" \t"))
    return "\n".join(_out)


def binding_refusal(
    source: str,
    imports: tuple[ModelPlaceImport, ...],
) -> ModelPlaceRefusal | None:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return ModelPlaceRefusal(
            reason=EnumPlaceRefusal.SOURCE_DOES_NOT_PARSE,
            path="",
            name="",
        )

    def bound_name(imp: ModelPlaceImport) -> str:
        return imp.alias if imp.alias else imp.name

    def is_identical_alias(
        node: ast.ImportFrom, alias: ast.alias, imp: ModelPlaceImport
    ) -> bool:
        return (
            node.level == 0
            and node.module == imp.module
            and alias.name == imp.name
            and (alias.asname or "") == imp.alias
        )

    def is_identical(imp: ModelPlaceImport) -> bool:
        for node in tree.body:
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if is_identical_alias(node, alias, imp):
                        return True
        return False

    def has_other_binding(imp: ModelPlaceImport) -> bool:
        target = bound_name(imp)
        # Walk module scope only: do not descend into function/class bodies.
        stack: list[ast.AST] = list(tree.body)
        while stack:
            node = stack.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if node.name == target:
                    return True
                continue
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    bound = alias.asname if alias.asname else alias.name
                    if bound == target and not is_identical_alias(node, alias, imp):
                        return True
                continue
            if isinstance(node, ast.Import):
                for alias in node.names:
                    bound = alias.asname if alias.asname else alias.name.split(".")[0]
                    if bound == target:
                        return True
                continue
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                if node.id == target:
                    return True
                continue
            if isinstance(node, ast.ExceptHandler) and node.name == target:
                return True
            for child in ast.iter_child_nodes(node):
                stack.append(child)
        return False

    seen: dict[str, tuple[str, str]] = {}
    for imp in imports:
        name = bound_name(imp)
        key = (imp.module, imp.name)
        if name in seen and seen[name] != key:
            return ModelPlaceRefusal(
                reason=EnumPlaceRefusal.IMPORT_CONFLICT,
                path="",
                name=name,
            )
        seen[name] = key

    for imp in imports:
        if has_other_binding(imp):
            return ModelPlaceRefusal(
                reason=EnumPlaceRefusal.IMPORT_CONFLICT,
                path="",
                name=bound_name(imp),
            )

    lines = source.splitlines()
    for imp in imports:
        if is_identical(imp):
            continue
        candidates: list[ast.ImportFrom] = []
        for node in tree.body:
            if (
                isinstance(node, ast.ImportFrom)
                and node.level == 0
                and node.module == imp.module
                and all(alias.asname is None for alias in node.names)
            ):
                candidates.append(node)
        if not candidates:
            return ModelPlaceRefusal(
                reason=EnumPlaceRefusal.IMPORT_LINE_MISSING,
                path="",
                name=imp.module,
            )
        for node in candidates:
            first = node.lineno - 1
            last = node.end_lineno if node.end_lineno is not None else node.lineno
            for line in lines[first:last]:
                if "#" in line:
                    return ModelPlaceRefusal(
                        reason=EnumPlaceRefusal.IMPORT_LINE_COMMENTED,
                        path="",
                        name=imp.module,
                    )
    return None


def ordered_names(
    names: tuple[str, ...],
) -> tuple[str, ...]:
    def rank(name: str) -> int:
        if len(name) > 1 and name.isupper():
            return 0
        if name[:1].isupper():
            return 1
        return 2

    def natural_key(name: str) -> tuple[tuple[int, int, str], ...]:
        parts: list[tuple[int, int, str]] = []
        for run in re.findall(r"\d+|\D+", name.lower()):
            if run.isdigit():
                parts.append((0, int(run), ""))
            else:
                parts.append((1, 0, run))
        return tuple(parts)

    return tuple(sorted(names, key=lambda name: (rank(name), natural_key(name), name)))


def import_line_merged(
    source: str,
    imports: tuple[ModelPlaceImport, ...],
) -> str:
    if "\r\n" in source:
        eol = "\r\n"
    elif "\n" in source:
        eol = "\n"
    elif "\r" in source:
        eol = "\r"
    else:
        eol = "\n"
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return source
    existing: set[tuple[str, str, str]] = set()
    first_by_module: dict[str, ast.ImportFrom] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and node.module is not None
        ):
            for alias in node.names:
                existing.add((node.module, alias.name, alias.asname or ""))
            if all(alias.asname is None for alias in node.names):
                first_by_module.setdefault(node.module, node)
    new_imports = tuple(
        item for item in imports if (item.module, item.name, item.alias) not in existing
    )
    if not new_imports:
        return source
    lines = source.splitlines(True)
    edits: list[tuple[int, int, list[str]]] = []
    for module, target in first_by_module.items():
        module_new = tuple(item for item in new_imports if item.module == module)
        if not module_new:
            continue
        present = tuple(alias.name for alias in target.names)
        new_plain = tuple(
            item.name
            for item in module_new
            if item.alias == "" and item.name not in present
        )
        alias_items = tuple(item for item in module_new if item.alias != "")
        if not new_plain and not alias_items:
            continue
        first = target.lineno - 1
        last = target.end_lineno - 1 if target.end_lineno is not None else first
        replacement: list[str]
        if new_plain:
            merged: list[str] = []
            for name in present + new_plain:
                if name not in merged:
                    merged.append(name)
            replacement = [f"from {module} import ({eol}"]
            for name in ordered_names(tuple(merged)):
                replacement.append(f"    {name},{eol}")
            replacement.append(f"){eol}")
        else:
            replacement = lines[first : last + 1]
        if alias_items and replacement and not replacement[-1].endswith(("\n", "\r")):
            replacement[-1] = replacement[-1] + eol
        for item in alias_items:
            replacement.append(f"from {module} import {item.name} as {item.alias}{eol}")
        edits.append((first, last, replacement))
    for first, last, replacement in sorted(
        edits, key=lambda edit: edit[0], reverse=True
    ):
        lines[first : last + 1] = replacement
    return "".join(lines)


def module_refusal(
    path: str,
    source: str,
) -> ModelPlaceRefusal | None:
    try:
        compile(source, path, "exec", dont_inherit=True)
    except Exception:
        return ModelPlaceRefusal(
            reason=EnumPlaceRefusal.MODULE_DOES_NOT_COMPILE,
            path=path,
            name="",
        )
    result = bound_and_read(source)
    if result is None:
        return ModelPlaceRefusal(
            reason=EnumPlaceRefusal.UNRESOLVED_NAME,
            path=path,
            name="",
        )
    bound, read = result
    allowed_dunder: frozenset[str] = frozenset(
        {
            "__annotations__",
            "__builtins__",
            "__cached__",
            "__class__",
            "__doc__",
            "__file__",
            "__loader__",
            "__module__",
            "__name__",
            "__package__",
            "__path__",
            "__qualname__",
            "__spec__",
        }
    )
    builtin_names: frozenset[str] = frozenset(dir(builtins))
    function_bound: set[str] = set()
    try:
        tree = ast.parse(source)
    except Exception:
        tree = None
    if tree is not None:
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                function_bound.add(node.id)
            elif isinstance(node, ast.arg):
                function_bound.add(node.arg)
            elif isinstance(
                node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
            ):
                function_bound.add(node.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    function_bound.add(alias.asname or alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name != "*":
                        function_bound.add(alias.asname or alias.name)
            elif isinstance(node, ast.ExceptHandler) and node.name is not None:
                function_bound.add(node.name)
            elif isinstance(node, ast.comprehension):
                for target_node in ast.walk(node.target):
                    if isinstance(target_node, ast.Name):
                        function_bound.add(target_node.id)
    for name in sorted(read):
        if name in bound:
            continue
        if len(name) >= 4 and name.startswith("__") and name.endswith("__"):
            if name in function_bound or name in allowed_dunder:
                continue
            return ModelPlaceRefusal(
                reason=EnumPlaceRefusal.UNRESOLVED_NAME,
                path=path,
                name=name,
            )
        if name in builtin_names:
            continue
        return ModelPlaceRefusal(
            reason=EnumPlaceRefusal.UNRESOLVED_NAME,
            path=path,
            name=name,
        )
    return None


def place(
    files: tuple[ModelPlaceFile, ...],
    answers: tuple[ModelPlaceAnswer, ...],
    placements: tuple[ModelPlaceOperation, ...],
) -> ModelFramePlaceComputeResult:
    def refusal_outcome(refusal: ModelPlaceRefusal) -> ModelFramePlaceComputeResult:
        return ModelFramePlaceComputeResult(
            files=(), ranges=(), refusal=refusal, digest=""
        )

    def make_refusal(
        reason: EnumPlaceRefusal, path: str, name: str
    ) -> ModelPlaceRefusal:
        return ModelPlaceRefusal(reason=reason, path=path, name=name)

    def split_keepends(text: str) -> list[str]:
        lines: list[str] = []
        start = 0
        i = 0
        while i < len(text):
            if text[i] == "\r" and i + 1 < len(text) and text[i + 1] == "\n":
                lines.append(text[start : i + 2])
                i += 2
                start = i
            elif text[i] == "\n":
                lines.append(text[start : i + 1])
                i += 1
                start = i
            else:
                i += 1
        if start < len(text):
            lines.append(text[start:])
        return lines

    def has_wildcard(source: str) -> bool:
        try:
            tree = ast.parse(source)
        except Exception:
            return False
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name == "*":
                        return True
        return False

    def top_level_defs(source: str) -> list[ast.stmt]:
        try:
            tree = ast.parse(source)
        except Exception:
            return []
        return list(tree.body)

    def kind_of(node: ast.stmt) -> str:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return "function"
        if node.__class__.__name__ == "ClassDef":
            return "class"
        return "other"

    def count_kind(source: str, name: str, kind: str) -> int:
        return sum(
            1
            for node in top_level_defs(source)
            if kind_of(node) == kind and getattr(node, "name", None) == name
        )

    def definition_text(source: str, first: int, last: int) -> str:
        lines = split_keepends(source)
        return "\n".join(line.rstrip("\r\n") for line in lines[first - 1 : last])

    def apply_lines_replaced(
        text: str, marks: list[int], first: int, last: int, new_text: str
    ) -> tuple[str, list[int]]:
        result = lines_replaced(text, first, last, new_text)
        old_lines = split_keepends(text)
        new_lines = split_keepends(result)
        old_segment = max(0, last - first + 1) if last >= first else 0
        new_segment = len(new_lines) - len(old_lines) + old_segment
        if new_segment < 0:
            new_segment = 0
        new_marks = marks[: first - 1] + [0] * new_segment + marks[last:]
        return result, new_marks

    def import_blocks(source: str) -> list[tuple[int, int, str]]:
        try:
            tree = ast.parse(source)
        except Exception:
            return []
        blocks: list[tuple[int, int, str]] = []
        lines = split_keepends(source)
        for node in tree.body:
            if isinstance(node, ast.ImportFrom):
                first = node.lineno
                last = getattr(node, "end_lineno", node.lineno)
                segment = "".join(lines[first - 1 : last])
                blocks.append((first, last, segment))
        return blocks

    def apply_import_merge(
        text: str, marks: list[int], imports: tuple[ModelPlaceImport, ...]
    ) -> tuple[str, list[int]]:
        merged = import_line_merged(text, imports)
        if merged == text:
            return merged, marks
        before_blocks = import_blocks(text)
        after_blocks = import_blocks(merged)
        before_segments = {seg for _, _, seg in before_blocks}
        after_segments = {seg for _, _, seg in after_blocks}
        changed_after: set[int] = set()
        for first, last, seg in after_blocks:
            if seg not in before_segments:
                for ln in range(first, last + 1):
                    changed_after.add(ln)
        changed_before: set[int] = set()
        for first, last, seg in before_blocks:
            if seg not in after_segments:
                for ln in range(first, last + 1):
                    changed_before.add(ln)
        if not changed_after and not changed_before:
            # Fallback: use LCS alignment, marking unmatched lines new.
            old_lines = split_keepends(text)
            new_lines = split_keepends(merged)
            # LCS DP
            n = len(old_lines)
            m = len(new_lines)
            dp = [[0] * (m + 1) for _ in range(n + 1)]
            for i in range(n - 1, -1, -1):
                for j in range(m - 1, -1, -1):
                    if old_lines[i] == new_lines[j]:
                        dp[i][j] = dp[i + 1][j + 1] + 1
                    else:
                        dp[i][j] = max(dp[i + 1][j], dp[i][j + 1])
            new_marks: list[int] = []
            i = 0
            j = 0
            while i < n and j < m:
                if old_lines[i] == new_lines[j]:
                    new_marks.append(marks[i])
                    i += 1
                    j += 1
                elif dp[i + 1][j] >= dp[i][j + 1]:
                    i += 1
                else:
                    new_marks.append(0)
                    j += 1
            while j < m:
                new_marks.append(0)
                j += 1
            return merged, new_marks
        # Align non-changed lines in order; changed import lines are new.
        # Build lists of unchanged before/after lines (by position, not text search).
        old_lines = split_keepends(text)
        new_lines = split_keepends(merged)
        # Use LCS but force changed lines to be unmatched.
        n = len(old_lines)
        m = len(new_lines)
        dp = [[0] * (m + 1) for _ in range(n + 1)]
        for i in range(n - 1, -1, -1):
            for j in range(m - 1, -1, -1):
                if (i + 1) in changed_before or (j + 1) in changed_after:
                    dp[i][j] = max(dp[i + 1][j], dp[i][j + 1])
                elif old_lines[i] == new_lines[j]:
                    dp[i][j] = dp[i + 1][j + 1] + 1
                else:
                    dp[i][j] = max(dp[i + 1][j], dp[i][j + 1])
        new_marks = []
        i = 0
        j = 0
        while i < n and j < m:
            if (
                (i + 1) not in changed_before
                and (j + 1) not in changed_after
                and old_lines[i] == new_lines[j]
            ):
                new_marks.append(marks[i])
                i += 1
                j += 1
            elif (i + 1) in changed_before:
                i += 1
            elif (j + 1) in changed_after:
                new_marks.append(0)
                j += 1
            elif dp[i + 1][j] >= dp[i][j + 1]:
                i += 1
            else:
                new_marks.append(0)
                j += 1
        while i < n:
            i += 1
        while j < m:
            new_marks.append(0)
            j += 1
        return merged, new_marks

    initial_refusal = request_refusal(files, answers)
    if initial_refusal is not None:
        return refusal_outcome(initial_refusal)

    current: dict[str, str] = {}
    present: dict[str, str] = {}
    marks_by_path: dict[str, list[int]] = {}
    for entry in files:
        present[entry.file.relative_path] = entry.file.content
        current[entry.file.relative_path] = entry.file.content
        marks_by_path[entry.file.relative_path] = list(
            range(1, len(split_keepends(entry.file.content)) + 1)
        )

    answer_by_id: dict[str, ModelPlaceAnswer] = {}
    for ans in answers:
        answer_by_id[ans.answer_id] = ans

    for placement in placements:
        path = placement.path
        name = placement.name
        if path not in present:
            return refusal_outcome(
                make_refusal(EnumPlaceRefusal.FILE_NOT_GIVEN, path, name)
            )
        before_text = current[path]
        try:
            ast.parse(before_text)
        except Exception:
            return refusal_outcome(
                make_refusal(EnumPlaceRefusal.SOURCE_DOES_NOT_PARSE, path, name)
            )
        if has_wildcard(before_text):
            return refusal_outcome(
                make_refusal(EnumPlaceRefusal.WILDCARD_IMPORT, path, name)
            )

        new_text = before_text
        new_marks = list(marks_by_path[path])

        if placement.operation == EnumPlaceOperation.BODY:
            if placement.answer_id not in answer_by_id:
                return refusal_outcome(
                    make_refusal(
                        EnumPlaceRefusal.ANSWER_NOT_GIVEN, path, placement.answer_id
                    )
                )
            answer = answer_by_id[placement.answer_id]
            result = answer_statements(answer.text, name)
            if result.refusal is not None:
                return refusal_outcome(
                    ModelPlaceRefusal(
                        reason=result.refusal.reason,
                        path=path,
                        name=result.refusal.name,
                    )
                )
            info = definition_lines(before_text, name)
            if info.count == 0:
                return refusal_outcome(
                    make_refusal(EnumPlaceRefusal.DEFINITION_NOT_FOUND, path, name)
                )
            if info.count > 1:
                return refusal_outcome(
                    make_refusal(EnumPlaceRefusal.DEFINITION_TWICE, path, name)
                )
            if count_kind(before_text, name, "function") != 1:
                return refusal_outcome(
                    make_refusal(EnumPlaceRefusal.DEFINITION_NOT_FOUND, path, name)
                )
            body_info = open_body_lines(before_text, name)
            first = body_info.first
            last = body_info.last
            if placement.replaces_sha256 == "":
                if body_info.count != 1:
                    return refusal_outcome(
                        make_refusal(EnumPlaceRefusal.TARGET_NOT_OPEN, path, name)
                    )
            else:
                lines = split_keepends(before_text)
                if first == 0:
                    replaced_bytes = b""
                else:
                    replaced_bytes = "".join(lines[first - 1 : last]).encode("utf-8")
                if (
                    hashlib.sha256(replaced_bytes).hexdigest()
                    != placement.replaces_sha256
                ):
                    return refusal_outcome(
                        make_refusal(
                            EnumPlaceRefusal.REPLACED_DIGEST_MISMATCH, path, name
                        )
                    )
            if signature_differs(before_text, name, result.text):
                return refusal_outcome(
                    make_refusal(EnumPlaceRefusal.ANSWER_SIGNATURE_DIFFERS, path, name)
                )
            indented = body_indented(before_text, name, result.text)
            new_text, new_marks = apply_lines_replaced(
                before_text, new_marks, first, last, indented
            )
        elif placement.operation in (
            EnumPlaceOperation.OPEN_FUNCTION,
            EnumPlaceOperation.TYPES_TO_SHARED,
        ):
            expected_kind = (
                "function"
                if placement.operation == EnumPlaceOperation.OPEN_FUNCTION
                else "class"
            )
            try:
                src_tree = ast.parse(placement.source)
                src_nodes = list(src_tree.body)
            except Exception:
                return refusal_outcome(
                    make_refusal(EnumPlaceRefusal.SOURCE_NOT_ONE_DEFINITION, path, name)
                )
            if (
                len(src_nodes) != 1
                or kind_of(src_nodes[0]) != expected_kind
                or getattr(src_nodes[0], "name", None) != name
            ):
                return refusal_outcome(
                    make_refusal(EnumPlaceRefusal.SOURCE_NOT_ONE_DEFINITION, path, name)
                )
            if placement.operation == EnumPlaceOperation.OPEN_FUNCTION:
                src_body = open_body_lines(placement.source, name)
                if src_body.count != 1:
                    return refusal_outcome(
                        make_refusal(EnumPlaceRefusal.SOURCE_NOT_OPEN, path, name)
                    )
            src_info = definition_lines(placement.source, name)
            src_text = definition_text(placement.source, src_info.first, src_info.last)
            target_info = definition_lines(before_text, name)
            if target_info.count > 1:
                return refusal_outcome(
                    make_refusal(EnumPlaceRefusal.DEFINITION_TWICE, path, name)
                )
            if target_info.count == 1:
                if count_kind(before_text, name, expected_kind) != 1:
                    return refusal_outcome(
                        make_refusal(EnumPlaceRefusal.DEFINITION_TWICE, path, name)
                    )
                new_text, new_marks = apply_lines_replaced(
                    before_text,
                    new_marks,
                    target_info.first,
                    target_info.last,
                    src_text,
                )
            else:
                if placement.before_class == "":
                    return refusal_outcome(
                        make_refusal(
                            EnumPlaceRefusal.DEFINITION_NOT_FOUND,
                            path,
                            placement.before_class,
                        )
                    )
                before_info = definition_lines(before_text, placement.before_class)
                if before_info.count == 0:
                    return refusal_outcome(
                        make_refusal(
                            EnumPlaceRefusal.DEFINITION_NOT_FOUND,
                            path,
                            placement.before_class,
                        )
                    )
                if before_info.count > 1:
                    return refusal_outcome(
                        make_refusal(
                            EnumPlaceRefusal.DEFINITION_TWICE,
                            path,
                            placement.before_class,
                        )
                    )
                if count_kind(before_text, placement.before_class, "class") != 1:
                    return refusal_outcome(
                        make_refusal(
                            EnumPlaceRefusal.DEFINITION_NOT_FOUND,
                            path,
                            placement.before_class,
                        )
                    )
                inserted = src_text + "\n\n\n"
                new_text, new_marks = apply_lines_replaced(
                    before_text,
                    new_marks,
                    before_info.first,
                    before_info.first - 1,
                    inserted,
                )
        else:
            return refusal_outcome(
                make_refusal(EnumPlaceRefusal.DEFINITION_NOT_FOUND, path, name)
            )

        bind_refusal = binding_refusal(before_text, placement.imports)
        if bind_refusal is not None:
            return refusal_outcome(
                ModelPlaceRefusal(
                    reason=bind_refusal.reason, path=path, name=bind_refusal.name
                )
            )
        new_text, new_marks = apply_import_merge(new_text, new_marks, placement.imports)
        current[path] = new_text
        marks_by_path[path] = new_marks

    changed_paths = sorted(p for p in present if current[p] != present[p])

    for p in changed_paths:
        mod_refusal = module_refusal(p, current[p])
        if mod_refusal is not None:
            return refusal_outcome(mod_refusal)

    ranges: list[ModelPlaceRange] = []
    for p in changed_paths:
        marks = marks_by_path[p]
        total_present = len(split_keepends(present[p]))
        # Walk segments between kept lines.
        idx = 0
        prev_kept = 0
        while idx < len(marks):
            if marks[idx] != 0:
                prev_kept = marks[idx]
                idx += 1
                continue
            seg_start = idx
            while idx < len(marks) and marks[idx] == 0:
                idx += 1
            seg_end = idx  # exclusive
            next_kept = marks[idx] if idx < len(marks) else total_present + 1
            if seg_end > seg_start or next_kept > prev_kept + 1:
                ranges.append(
                    ModelPlaceRange(
                        relative_path=p,
                        present_first=prev_kept + 1,
                        present_last=next_kept - 1,
                        returned_first=seg_start + 1,
                        returned_last=seg_end,
                    )
                )
            prev_kept = next_kept - 1 if idx >= len(marks) else prev_kept
            # If next is kept, loop will handle it; prev_kept updated there.
            # For trailing segment, loop ends.
        # Pure deletions with no new lines are handled when a kept line
        # follows a gap: the above only triggers on new-line segments.
        # Re-scan for gaps between kept lines with no new lines.
        # Build kept positions and check gaps.
        kept_positions: list[tuple[int, int]] = [
            (i + 1, mark) for i, mark in enumerate(marks) if mark != 0
        ]
        existing = {
            (r.present_first, r.present_last) for r in ranges if r.relative_path == p
        }
        prev_mark = 0
        for pos, mark in kept_positions:
            if mark > prev_mark + 1 and (prev_mark + 1, mark - 1) not in existing:
                ranges.append(
                    ModelPlaceRange(
                        relative_path=p,
                        present_first=prev_mark + 1,
                        present_last=mark - 1,
                        returned_first=pos,
                        returned_last=pos - 1,
                    )
                )
            prev_mark = mark
            # Only if there was a trailing deletion (no new lines after last kept)
            # and the last segment was not already recorded.
        if (
            total_present > prev_mark and (prev_mark + 1, total_present) not in existing
        ) and not (len(marks) > 0 and marks[-1] == 0):
            ranges.append(
                ModelPlaceRange(
                    relative_path=p,
                    present_first=prev_mark + 1,
                    present_last=total_present,
                    returned_first=len(marks) + 1,
                    returned_last=len(marks),
                )
            )
    ranges.sort(key=lambda r: (r.relative_path, r.present_first))

    out_files = tuple(
        ModelGeneratedFile(relative_path=p, content=current[p]) for p in changed_paths
    )
    outcome_without_digest = ModelFramePlaceComputeResult(
        files=out_files, ranges=tuple(ranges), refusal=None, digest=""
    )
    outcome_dump = outcome_without_digest.model_dump(mode="json")
    outcome_dump.pop("digest", None)
    request_dump = {
        "files": [f.model_dump(mode="json") for f in files],
        "answers": [a.model_dump(mode="json") for a in answers],
        "placements": [pl.model_dump(mode="json") for pl in placements],
    }
    payload = json.dumps(
        [request_dump, outcome_dump],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    return ModelFramePlaceComputeResult(
        files=out_files, ranges=tuple(ranges), refusal=None, digest=digest
    )
