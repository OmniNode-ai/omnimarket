# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Move a generated frame's shared types to shared packages and write its service Protocol.

``move_typed_to_shared.py <request.json> <frame_output.json> [--apply ROOT | --check ROOT]``

Every name, path and text comes from the request or is read from the frame. Class
bodies are copied from the frame's source as they stand, except a field the request
gives an alias. A declared type the request names as existing is checked against the
repository's own and imported, not written. The handler's class and decisions replace
those of the handler file in the tree; its other lines stay. Without a flag the files
are printed as JSON; the same inputs give the same bytes.
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

_LINE_LIMIT = 88


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Move(_Strict):
    path: str
    docstring: str
    names: tuple[str, ...]


class ServiceProtocol(_Strict):
    path: str
    docstring: str
    name: str
    class_docstring: str
    handler_class: str
    method: str


class Existing(_Strict):
    name: str
    module: str


class Alias(_Strict):
    record: str
    field: str
    constant: str
    module: str


class Request(_Strict):
    repo_root: str
    existing: tuple[Existing, ...]
    aliases: tuple[Alias, ...]
    dropped_imports: tuple[str, ...]
    models_path: str
    handler_path: str
    dropped_paths: tuple[str, ...]
    frame_root: str
    moves: tuple[Move, ...]
    service_protocol: ServiceProtocol


def module_of(path: str) -> str:
    return path.removeprefix("src/").removesuffix(".py").replace("/", ".")


def name_order(name: str) -> tuple[int, str]:
    """Constants, then classes, then the rest, as the import sorter writes them."""
    return (0 if name.isupper() else 1 if name[0].isupper() else 2), name


def import_line(module: str, names: set[str]) -> str:
    ordered = sorted(names, key=name_order)
    line = f"from {module} import {', '.join(ordered)}"
    if len(line) <= _LINE_LIMIT:
        return line
    body = "".join(f"    {name},\n" for name in ordered)
    return f"from {module} import (\n{body})"


def import_block(imports: dict[str, set[str]]) -> str:
    """Import lines in the three groups the formatter keeps: standard, others, ours."""
    groups: list[list[str]] = [[], [], []]
    for module in sorted(imports):
        top = module.split(".")[0]
        rank = 0 if top in sys.stdlib_module_names else 2 if top == "omnimarket" else 1
        groups[rank].append(import_line(module, imports[module]))
    return "\n\n".join("\n".join(group) for group in groups if group)


def module_text(
    header: str, docstring: str, imports: dict[str, set[str]], bodies: list[str]
) -> str:
    head = f'{header}"""{docstring}"""\n\nfrom __future__ import annotations\n\n'
    return head + import_block(imports) + "\n\n\n" + "\n\n\n".join(bodies) + "\n"


def used_names(node: ast.AST) -> set[str]:
    return {child.id for child in ast.walk(node) if isinstance(child, ast.Name)}


def header_of(source: str) -> str:
    return "".join(
        line for line in source.splitlines(keepends=True) if line.startswith("#")
    )


def enum_members(node: ast.ClassDef) -> dict[str, object]:
    return {
        item.targets[0].id: item.value.value
        for item in node.body
        if isinstance(item, ast.Assign)
        and isinstance(item.targets[0], ast.Name)
        and isinstance(item.value, ast.Constant)
    }


def check_existing(root: Path, existing: Existing, declared: ast.ClassDef) -> None:
    source = root / "src" / f"{existing.module.replace('.', '/')}.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    found = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == existing.name
    )
    if enum_members(found) != enum_members(declared):
        raise SystemExit(
            f"refused: {existing.name} is declared with other members than {source.name}"
        )


def aliased(segment: str, node: ast.ClassDef, alias: Alias) -> str:
    statement = next(
        item
        for item in node.body
        if isinstance(item, ast.AnnAssign)
        and isinstance(item.target, ast.Name)
        and item.target.id == alias.field
    )
    if statement.value is not None:
        raise SystemExit(f"refused: {alias.record}.{alias.field} already has a value")
    written = f"{alias.field}: {ast.unparse(statement.annotation)}"
    call = f"Field(serialization_alias={alias.constant})"
    line = f"    {written} = {call}"
    if len(line) > _LINE_LIMIT:
        line = (
            f"    {written} = Field(\n"
            f"        serialization_alias={alias.constant}\n    )"
        )
    if segment.count(f"    {written}") != 1:
        raise SystemExit(f"refused: the line of {alias.record}.{alias.field}")
    return segment.replace(f"    {written}", line)


def merge_handler(
    existing: str, generated: str, names: set[str], dropped: tuple[str, ...]
) -> str:
    """The existing handler with the generated class, decisions and imports put in."""

    def span(node: ast.stmt) -> tuple[int, int]:
        assert node.end_lineno is not None
        return node.lineno - 1, node.end_lineno

    new_lines = generated.splitlines(keepends=True)
    wanted: dict[str, str] = {}
    for node in ast.parse(generated).body:
        key = None
        if isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name in names:
            key = node.name
        elif isinstance(node, ast.ImportFrom) and str(node.module).startswith(
            "omnimarket."
        ):
            key = str(node.module)
        if key:
            start, end = span(node)
            wanted[key] = "".join(new_lines[start:end])
    lines = existing.splitlines(keepends=True)
    changes: list[tuple[int, int, str]] = []
    seen: set[str] = set()
    for node in ast.parse(existing).body:
        key = None
        if isinstance(node, (ast.ClassDef, ast.FunctionDef)):
            key = node.name
        elif isinstance(node, ast.ImportFrom):
            key = str(node.module)
        if key in wanted:
            seen.add(key)
            changes.append((*span(node), wanted[key]))
        elif key in dropped:
            changes.append((*span(node), ""))
    absent = sorted(set(wanted) - seen)
    if set(absent) & names:
        raise SystemExit(f"refused: the handler in the tree lacks {absent}")
    for module in absent:
        # An import the tree does not have yet goes before the first of ours after it.
        later = next(
            node
            for node in ast.parse(existing).body
            if isinstance(node, ast.ImportFrom)
            and str(node.module).startswith("omnimarket.")
            and str(node.module) > module
            and str(node.module) not in dropped
        )
        changes.append((later.lineno - 1, later.lineno - 1, wanted[module]))
    for start, end, text in sorted(changes, key=lambda c: (c[0], c[1]), reverse=True):
        lines[start:end] = [text]
    return "".join(lines)


def build(request: Request, frame: dict[str, object], base: Path) -> dict[str, str]:
    root = (base / request.repo_root).resolve()
    entries = frame["files"]
    assert isinstance(entries, list)
    files = {entry["relative_path"]: entry["content"] for entry in entries}
    models_source = files[request.models_path]
    tree = ast.parse(models_source)
    origins: dict[str, str] = {}
    classes: dict[str, ast.ClassDef] = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module != "__future__":
            origins.update({alias.name: str(node.module) for alias in node.names})
        elif isinstance(node, ast.ClassDef):
            classes[node.name] = node

    moved = {
        name: module_of(move.path) for move in request.moves for name in move.names
    }
    for existing in request.existing:
        check_existing(root, existing, classes[existing.name])
        moved[existing.name] = existing.module
    if set(moved) != set(classes):
        raise SystemExit(
            f"refused: the moves name {sorted(moved)}, the frame holds {sorted(classes)}"
        )

    output: dict[str, str] = {}
    for move in request.moves:
        imports: dict[str, set[str]] = {}
        bodies = []
        for name in move.names:
            node = classes[name]
            for used in sorted(used_names(node)):
                source = moved.get(used) or origins.get(used)
                if source and source != module_of(move.path):
                    imports.setdefault(source, set()).add(used)
            segment = str(ast.get_source_segment(models_source, node))
            for alias in request.aliases:
                if alias.record == name:
                    segment = aliased(segment, node, alias)
                    imports.setdefault("pydantic", set()).add("Field")
                    imports.setdefault(alias.module, set()).add(alias.constant)
            bodies.append(segment)
        output[move.path] = module_text(
            header_of(models_source), move.docstring, imports, bodies
        )

    handler_source = files[request.handler_path]
    handler_tree = ast.parse(handler_source)
    old_module = module_of(f"{request.frame_root}/{request.models_path}")
    old_import = next(
        node
        for node in handler_tree.body
        if isinstance(node, ast.ImportFrom) and node.module == old_module
    )
    new_imports: dict[str, set[str]] = {}
    for alias in old_import.names:
        new_imports.setdefault(moved[alias.name], set()).add(alias.name)
    lines = handler_source.splitlines(keepends=True)
    assert old_import.end_lineno is not None
    lines[old_import.lineno - 1 : old_import.end_lineno] = [
        import_block(new_imports) + "\n"
    ]

    service = request.service_protocol
    handler = next(
        node
        for node in handler_tree.body
        if isinstance(node, ast.ClassDef) and node.name == service.handler_class
    )
    method = next(
        node
        for node in handler.body
        if isinstance(node, ast.FunctionDef) and node.name == service.method
    )
    signature = (
        f"    def {method.name}({ast.unparse(method.args)}) -> "
        f"{ast.unparse(method.returns) if method.returns else 'None'}: ..."
    )
    if len(signature) > _LINE_LIMIT:
        arguments = ", ".join(ast.unparse(argument) for argument in method.args.args)
        signature = (
            f"    def {method.name}(\n        {arguments}\n    ) -> "
            f"{ast.unparse(method.returns) if method.returns else 'None'}: ..."
        )
    protocol_imports: dict[str, set[str]] = {
        "typing": {"Protocol", "runtime_checkable"}
    }
    annotations = [argument.annotation for argument in method.args.args] + [
        method.returns
    ]
    for annotation in annotations:
        if annotation is not None:
            for used in used_names(annotation):
                protocol_imports.setdefault(moved[used], set()).add(used)
    body = (
        "@runtime_checkable\n"
        f"class {service.name}(Protocol):\n"
        f'    """{service.class_docstring}"""\n\n{signature}'
    )
    output[service.path] = module_text(
        header_of(handler_source), service.docstring, protocol_imports, [body]
    )

    for relative, content in files.items():
        if relative in request.dropped_paths:
            continue
        if relative == request.handler_path:
            target = root / request.frame_root / relative
            functions = {
                node.name
                for node in handler_tree.body
                if isinstance(node, (ast.ClassDef, ast.FunctionDef))
            }
            content = merge_handler(
                target.read_text(encoding="utf-8"),
                "".join(lines),
                functions,
                request.dropped_imports,
            )
        output[f"{request.frame_root}/{relative}"] = content
    return dict(sorted(output.items()))


def emit(files: dict[str, str], flags: list[str]) -> int:
    if not flags:
        entries = [
            {"path": path, "content": content} for path, content in files.items()
        ]
        sys.stdout.write(json.dumps({"files": entries}, indent=2) + "\n")
        return 0
    mode, root = flags[0], Path(flags[1])
    different = []
    for path, content in files.items():
        target = root / path
        if mode == "--apply":
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        elif not target.is_file() or target.read_text(encoding="utf-8") != content:
            different.append(path)
    for path in different:
        sys.stderr.write(f"differs from the program's output: {path}\n")
    return 1 if different else 0


def read_request[RequestT: BaseModel](model: type[RequestT], path: str) -> RequestT:
    """Read a request file, naming each missing or unknown field on refusal."""
    try:
        return model.model_validate_json(Path(path).read_text(encoding="utf-8"))
    except ValidationError as error:
        wording = {
            "missing": "missing needed field",
            "extra_forbidden": "unknown field",
        }
        for entry in error.errors():
            where = ".".join(str(part) for part in entry["loc"])
            why = wording.get(entry["type"], entry["msg"])
            sys.stderr.write(f"refused: {why}: {where}\n")
        raise SystemExit(2) from error


def main(argv: list[str]) -> int:
    request = read_request(Request, argv[0])
    frame = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    return emit(build(request, frame, Path(argv[0]).resolve().parent), argv[2:])


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
