# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerNodeFrameJoin: write one node with several generated decisions (OMN-28784).

COMPUTE, in process: ``handle(ModelNodeFrameJoinRequest) -> ModelNodeFrameComputeResult``, declared in the
contract under ``in_process_handlers``. A refusal names the place in ``parameter`` and ends its ``reason`` with
``(member N)`` or ``(members N, M)``, the places of the members in the request, counted from 0.
"""

from __future__ import annotations

import ast
import hashlib
from collections.abc import Iterable, Sequence
from itertools import pairwise
from typing import Literal, NamedTuple, NoReturn

from omnimarket.codegen.models import ModelGeneratedFile
from omnimarket.nodes.node_node_frame_compute.container.container_frame_compute import (
    FRAME_COMPUTE,
    import_key,
    import_table,
    listed_import_text,
    natural_key,
    stem_text,
)
from omnimarket.nodes.node_node_frame_compute.container.container_frame_layout import (
    FRAME_LAYOUT,
    LayoutRefusedError,
    check_text,
    dotted_module,
    import_text,
    module_text,
    render_documents,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelFrameRefusal,
    ModelNodeFrameComputeResult,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_join import (
    ModelFrameJoinMember,
    ModelFrameJoinPart,
    ModelNodeFrameJoinRequest,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_layout_documents import (
    ModelFrameLayoutRoute,
)

_SPDX = (
    "# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.\n# SPDX-License-Identifier: MIT\n"
)


class _Written(NamedTuple):
    """One member as the layout wrote it."""

    result: ModelNodeFrameComputeResult
    files: dict[str, str]
    stem: str
    handler_class: str


class _Shared(NamedTuple):
    """One types or protocol file of one member: its imports and its class texts."""

    imports: list[tuple[str, str, str]]
    classes: dict[str, str]


class _JoinRefusedError(Exception):
    def __init__(self, refusal: ModelFrameRefusal) -> None:
        super().__init__(refusal.reason)
        self.refusal = refusal


def _refuse(
    reason: str, place: str, members: Iterable[int] = (), method: str = ""
) -> NoReturn:
    named = sorted(members)
    if named:
        word = "member" if len(named) == 1 else "members"
        reason = f"{reason} ({word} {', '.join(str(number) for number in named)})"
    raise _JoinRefusedError(
        ModelFrameRefusal(method=method, parameter=place, reason=reason)
    )


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _class_text(source: str, node: ast.ClassDef) -> str:
    """The lines of one class, from its first decorator to its end."""
    first = min([node.lineno, *(item.lineno for item in node.decorator_list)])
    return "\n".join(source.splitlines()[first - 1 : node.end_lineno])


def _read_shared(source: str) -> _Shared:
    imports: list[tuple[str, str, str]] = []
    classes: dict[str, str] = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.ImportFrom) and node.module != "__future__":
            imports.extend(
                (node.module or "", item.name, item.asname or "") for item in node.names
            )
        elif isinstance(node, ast.Import):
            imports.extend(("", item.name, item.asname or "") for item in node.names)
        elif isinstance(node, ast.ClassDef):
            classes[node.name] = _class_text(source, node)
    return _Shared(imports, classes)


def _check_request(request: ModelNodeFrameJoinRequest) -> int:
    """The refusals the request alone shows; answers the primary member's place."""
    if not request.members:
        _refuse("an empty member list", "members")
    primaries = [n for n, member in enumerate(request.members) if member.primary]
    if not primaries:
        _refuse("no primary member", "members")
    if len(primaries) > 1:
        _refuse("two primary members", "primary", primaries)
    operations: dict[str, int] = {}
    for number, member in enumerate(request.members):
        frame = member.layout.frame
        if frame.package_root != request.package_root:
            _refuse("another package root than the node's", "package_root", [number])
        if frame.node_kind != request.node_kind:
            _refuse("another node kind than the node's", "node_kind", [number])
        if member.operation in operations:
            _refuse(
                "one operation twice",
                member.operation,
                [operations[member.operation], number],
            )
        operations[member.operation] = number
        if member.layout.documents is not None:
            _refuse(
                "the node's document facts stand at the join only",
                "documents",
                [number],
            )
    return primaries[0]


def _lay_out_members(request: ModelNodeFrameJoinRequest) -> list[_Written]:
    written: list[_Written] = []
    for number, member in enumerate(request.members):
        result = FRAME_LAYOUT.handle(member.layout)
        if result.refusals:
            first = result.refusals[0]
            _refuse(first.reason, first.parameter, [number], first.method)
        name = member.layout.frame.node_name
        written.append(
            _Written(
                result,
                {item.relative_path: item.content for item in result.files},
                stem_text(name),
                f"Handler{name}",
            )
        )
    return written


def _check_handlers(written: Sequence[_Written]) -> None:
    files: dict[str, int] = {}
    classes: dict[str, int] = {}
    for number, member in enumerate(written):
        file = f"handler_{member.stem}.py"
        if file in files:
            _refuse("one handler file twice", file, [files[file], number])
        if member.handler_class in classes:
            _refuse(
                "one handler class twice",
                member.handler_class,
                [classes[member.handler_class], number],
            )
        files[file] = number
        classes[member.handler_class] = number


def _shared_files(
    request: ModelNodeFrameJoinRequest, written: Sequence[_Written]
) -> dict[tuple[int, str], _Shared]:
    """Every (member, path) of a types or protocol file, members in order; one path, one role."""
    roles: dict[str, tuple[str, int]] = {}
    shared: dict[tuple[int, str], _Shared] = {}
    for number, member in enumerate(request.members):
        declared = [("types", item.path) for item in member.layout.types_files]
        declared += [("protocol", item.path) for item in member.layout.protocol_files]
        for role, path in declared:
            seen_role, seen_member = roles.setdefault(path, (role, number))
            if seen_role != role:
                _refuse("one path in two file roles", path, [seen_member, number])
            shared[number, path] = _read_shared(written[number].files[path])
    return shared


def _docstrings(
    request: ModelNodeFrameJoinRequest, shared: dict[tuple[int, str], _Shared]
) -> dict[str, str]:
    paths = {path for _, path in shared}
    found: dict[str, str] = {}
    for item in request.docstrings:
        if item.path not in paths:
            _refuse("a docstring for a file no member writes", item.path)
        if item.path in found:
            _refuse("two docstrings for one file", item.path)
        check_text(item.docstring, item.path)
        found[item.path] = item.docstring
    for path in sorted(paths - found.keys()):
        _refuse(
            "a joined file without a docstring",
            path,
            [number for number, other in shared if other == path],
        )
    return found


def _bindings(
    request: ModelNodeFrameJoinRequest,
) -> list[tuple[int, str, str, str, bool]]:
    """Every (member, local name, module, original name, is existing) a member imports and uses, or takes.

    Read from the member's own protocol source, before the layout writes one alias for two.
    """
    found: list[tuple[int, str, str, str, bool]] = []
    for number, member in enumerate(request.members):
        frame = member.layout.frame
        tree = ast.parse(frame.protocol_source)
        sources = [tree, *(ast.parse(body.source) for body in frame.bodies)]
        used = {
            node.id
            for source in sources
            for node in ast.walk(source)
            if isinstance(node, ast.Name)
        }
        for local, entries in sorted(import_table(tree).items()):
            if local in used:
                found.extend(
                    (number, local, module, original, False)
                    for _, module, original, _ in sorted(entries)
                )
        found.extend(
            (number, item.name, item.module, item.name, True)
            for item in member.layout.existing
        )
    return found


def _check_names(
    request: ModelNodeFrameJoinRequest,
    written: Sequence[_Written],
    shared: dict[tuple[int, str], _Shared],
) -> None:
    modules = {dotted_module(path) for _, path in shared}
    defined: dict[str, int] = {}
    for (number, _), file in shared.items():
        for name in file.classes:
            defined.setdefault(name, number)
    for number, member in enumerate(written):
        if member.handler_class in defined:
            _refuse(
                "one class at two places",
                member.handler_class,
                [defined[member.handler_class], number],
            )
    for number, member in enumerate(written):
        defined.setdefault(member.handler_class, number)
    identities: dict[str, tuple[tuple[str, str], int]] = {}
    locals_of: dict[tuple[str, str], tuple[str, int]] = {}
    for number, local, module, original, existing in _bindings(request):
        identity = (module, original)
        seen_identity, seen_member = identities.setdefault(local, (identity, number))
        if seen_identity != identity:
            _refuse("one name for two imports", local, [seen_member, number])
        seen_local, seen_member = locals_of.setdefault(identity, (local, number))
        if seen_local != local:
            _refuse(
                "one import under two names",
                f"{module}.{original}" if module else original,
                [seen_member, number],
            )
        if module in modules and not existing:
            _refuse("an import of a file the join writes", local, [number])
        if local in defined and module not in modules:
            _refuse(
                "a name one member imports and one defines",
                local,
                [number, defined[local]],
            )


def _parts(shared: dict[tuple[int, str], _Shared]) -> tuple[ModelFrameJoinPart, ...]:
    return tuple(
        ModelFrameJoinPart(position=number, path=path, name=name, digest=_digest(text))
        for (number, path), file in shared.items()
        for name, text in file.classes.items()
    )


def join_same_path(
    parts: tuple[ModelFrameJoinPart, ...],
) -> tuple[ModelFrameJoinPart, ...] | ModelFrameRefusal:
    """Say which member's text each class of the joined files is taken from, and in which order.

    ``parts`` holds one entry for every top-level class of every member's types and protocol files: the members in
    request order, and the classes of one file in the order they stand in it. An entry is the member's place
    (``position``), the file (``path``), the class name (``name``) and the digest of the class text with its
    decorators (``digest``).

    Answer the owners: for every class name, the first entry of ``parts`` that has it, the owners in the order in
    which these first entries stand in ``parts``. A later entry with the name, the path and the digest of an owner
    adds nothing. No entry of ``parts`` gives no owner.

    Two faults end the reading; the entries are read in their order and the first faulty entry decides. Answer one
    ModelFrameRefusal, never owners beside it, with ``method`` the class name, ``parameter`` the path of the faulty
    entry, and ``reason`` as follows, where the two numbers are the positions of the name's owner and of the faulty
    entry, the smaller first:

    1. the faulty entry has the owner's name and path and another digest:
       "one class name with two texts (members N, M)";
    2. the faulty entry has the owner's name and another path, whatever its digest:
       "one class at two places: FIRST and SECOND (members N, M)", FIRST the owner's path and SECOND the faulty
       entry's path.
    """
    owners: dict[str, ModelFrameJoinPart] = {}
    for part in parts:
        if part.name not in owners:
            owners[part.name] = part
            continue
        owner = owners[part.name]
        if part.path != owner.path:
            first = owner.position
            second = part.position
            if second < first:
                first, second = second, first
            return ModelFrameRefusal(
                method=part.name,
                parameter=part.path,
                reason=f"one class at two places: {owner.path} and {part.path} (members {first}, {second})",
            )
        if part.digest != owner.digest:
            first = owner.position
            second = part.position
            if second < first:
                first, second = second, first
            return ModelFrameRefusal(
                method=part.name,
                parameter=part.path,
                reason=f"one class name with two texts (members {first}, {second})",
            )
    return tuple(owners.values())


def _check_existing(
    request: ModelNodeFrameJoinRequest,
    written_members: Sequence[_Written],
    owners: Sequence[ModelFrameJoinPart],
) -> None:
    """An ``existing`` name whose module the join writes is the class written there, with the same text."""
    paths = {dotted_module(part.path): part.path for part in owners}
    written = {(part.path, part.name): part for part in owners}
    node = f"{request.package_root}.node_{stem_text(request.node_name)}"
    node_modules = {node, f"{node}.handlers"} | {
        f"{node}.handlers.handler_{member.stem}" for member in written_members
    }
    for number, member in enumerate(request.members):
        for item in member.layout.existing:
            if item.module in node_modules:
                _refuse(
                    "an existing name the written module does not define",
                    f"{item.module}.{item.name}",
                    [number],
                )
        declared = [item for item in member.layout.existing if item.module in paths]
        if not declared:
            continue
        frame = FRAME_COMPUTE.handle(member.layout.frame)
        source = {f.relative_path: f.content for f in frame.complete_files}[
            frame.models_path
        ]
        classes = {
            node.name: _class_text(source, node)
            for node in ast.parse(source).body
            if isinstance(node, ast.ClassDef)
        }
        for item in declared:
            path = paths[item.module]
            owner = written.get((path, item.name))
            place = f"{item.module}.{item.name}"
            if owner is None:
                writer = next(part.position for part in owners if part.path == path)
                _refuse(
                    "an existing name the written module does not define",
                    place,
                    [number, writer],
                )
            if item.name not in classes or _digest(classes[item.name]) != owner.digest:
                _refuse(
                    "an existing name that differs from the class written there",
                    place,
                    [number, owner.position],
                )


def _without_docstring(text: str) -> str:
    """One class text without its class docstring and the blank lines after it."""
    lines = text.splitlines()
    node = ast.parse(text).body[0]
    assert isinstance(node, ast.ClassDef)
    docstring = node.body[0]
    end = docstring.end_lineno or docstring.lineno
    while end < len(lines) and not lines[end].strip():
        end += 1
    del lines[docstring.lineno - 1 : end]
    return "\n".join(lines)


def _bare_classes(
    request: ModelNodeFrameJoinRequest, shared: dict[tuple[int, str], _Shared]
) -> frozenset[tuple[str, str]]:
    """The (path, name) of every protocol class the request wants written without a docstring."""
    protocols = {
        item.name: item.path
        for member in request.members
        for item in member.layout.protocol_files
    }
    found: set[tuple[str, str]] = set()
    for name in request.bare_protocol_classes:
        if name not in protocols:
            _refuse("no protocol class of this name", name)
        if (protocols[name], name) in found:
            _refuse("a bare protocol class named twice", name)
        found.add((protocols[name], name))
    return frozenset(found)


def _docstring_lines(docstring: str) -> list[str]:
    """One function docstring at four blanks, as the frame writes it."""
    first, *rest = docstring.split("\n")
    if not rest:
        return [f'    """{first}"""']
    return [
        f'    """{first}',
        *[f"    {line}" if line else "" for line in rest],
        '    """',
    ]


def _protocol_docstrings(member: ModelFrameJoinMember) -> dict[str, str]:
    """Method name -> docstring of the member's own protocol."""
    frame = member.layout.frame
    return {
        method.name: ast.get_docstring(method) or ""
        for node in ast.parse(frame.protocol_source).body
        if isinstance(node, ast.ClassDef) and node.name == frame.protocol_name
        for method in node.body
        if isinstance(method, ast.FunctionDef)
    }


def _with_docstrings(source: str, member: ModelFrameJoinMember, number: int) -> str:
    """The member's handler with its protocol's docstring in every decision that holds none."""
    rules = _protocol_docstrings(member)
    decisions = {body.name for body in member.layout.frame.bodies}
    bare = [
        node
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef)
        and node.name in decisions
        and ast.get_docstring(node) is None
    ]
    if not bare:
        _refuse("every decision has a docstring already", member.operation, [number])
    lines = source.split("\n")
    for node in reversed(bare):
        if not rules.get(node.name):
            _refuse("the protocol method has no docstring", node.name, [number])
        statement = node.body[0]
        decorators = getattr(statement, "decorator_list", [])
        start = min([statement.lineno, *(d.lineno for d in decorators)]) - 1
        while not lines[start - 1].strip() or lines[start - 1].lstrip().startswith("#"):
            start -= 1
        if start < node.lineno:
            _refuse("a decision written on one line", node.name, [number])
        written = _docstring_lines(rules[node.name])
        if isinstance(statement, ast.FunctionDef | ast.ClassDef):
            written.append("")
        lines[start:start] = written
    return "\n".join(lines)


def _decision_docstrings(
    request: ModelNodeFrameJoinRequest,
    written: Sequence[_Written],
    folder: str,
    files: dict[str, str],
) -> None:
    """Write each asked member's protocol docstrings into its handler file under ``folder``, in ``files``."""
    operations = {member.operation: n for n, member in enumerate(request.members)}
    asked: list[int] = []
    for operation in request.decisions_with_protocol_docstring:
        if operation not in operations:
            _refuse("no member has this operation", operation)
        if operations[operation] in asked:
            _refuse("an operation named twice for its docstring", operation)
        asked.append(operations[operation])
    for number in asked:
        path = f"{folder}/handlers/handler_{written[number].stem}.py"
        files[path] = _with_docstrings(files[path], request.members[number], number)


def _one_name_per_line(
    request: ModelNodeFrameJoinRequest, files: dict[str, str]
) -> None:
    """Write each declared import of ``files`` in parentheses, one name per line."""
    for item in request.one_name_per_line_imports:
        place = f"{item.path}: {item.module}"
        source = files.get(item.path, "") if item.path.endswith(".py") else ""
        found = [
            node
            for node in ast.parse(source).body
            if isinstance(node, ast.ImportFrom)
            and node.module == item.module
            and node.lineno == node.end_lineno
        ]
        if len(found) != 1:
            _refuse("no one-line import of this module", place)
        lines = source.split("\n")
        names = [
            f"    {name.name} as {name.asname}," if name.asname else f"    {name.name},"
            for name in found[0].names
        ]
        lines[found[0].lineno - 1 : found[0].lineno] = [
            f"from {item.module} import (",
            *names,
            ")",
        ]
        files[item.path] = "\n".join(lines)


def _write_shared(
    owners: Sequence[ModelFrameJoinPart],
    shared: dict[tuple[int, str], _Shared],
    docstrings: dict[str, str],
    bare: frozenset[tuple[str, str]],
    top: str,
) -> dict[str, str]:
    """Each joined file: the union of its members' imports and its owners' texts, in the owners' order."""
    files: dict[str, str] = {}
    edges: dict[str, dict[str, set[int]]] = {}
    paths = {dotted_module(path): path for _, path in shared}
    for path in sorted({path for _, path in shared}):
        module = dotted_module(path)
        imports: list[tuple[str, str, str]] = []
        for (number, other), file in shared.items():
            if other != path:
                continue
            for entry in file.imports:
                if entry[0] == module:
                    continue
                imports.append(entry)
                if entry[0] in paths:
                    edges.setdefault(path, {}).setdefault(paths[entry[0]], set()).add(
                        number
                    )
        mine = [part for part in owners if part.path == path]
        _check_order(mine, shared)
        texts = [(part, shared[part.position, path]) for part in mine]
        body = "\n\n\n".join(
            _without_docstring(file.classes[part.name])
            if (path, part.name) in bare
            else file.classes[part.name]
            for part, file in texts
        )
        files[path] = module_text(
            _SPDX, docstrings[path], import_text(imports, top), body
        )
    _check_cycle(edges)
    return files


def _check_order(
    mine: Sequence[ModelFrameJoinPart], shared: dict[tuple[int, str], _Shared]
) -> None:
    """No field of a joined file names a class that stands after it."""
    place = {part.name: index for index, part in enumerate(mine)}
    for index, part in enumerate(mine):
        text = shared[part.position, part.path].classes[part.name]
        for statement in ast.walk(ast.parse(text)):
            if not isinstance(statement, ast.AnnAssign):
                continue
            for node in ast.walk(statement.annotation):
                if isinstance(node, ast.Name) and place.get(node.id, -1) > index:
                    _refuse(
                        "a class named before it stands",
                        node.id,
                        [part.position, mine[place[node.id]].position],
                    )


def _check_cycle(edges: dict[str, dict[str, set[int]]]) -> None:
    visited: set[str] = set()
    trail: list[str] = []

    def visit(path: str) -> None:
        trail.append(path)
        for target in sorted(edges.get(path, {})):
            if target in trail:
                ring = [*trail[trail.index(target) :], target]
                members: set[int] = set()
                for start, end in pairwise(ring):
                    members |= edges[start][end]
                _refuse("an import cycle of the joined files", target, members)
            if target not in visited:
                visit(target)
        trail.pop()
        visited.add(path)

    for path in sorted(edges):
        if path not in visited:
            visit(path)


def _write_node(
    request: ModelNodeFrameJoinRequest,
    written: Sequence[_Written],
    primary: int,
) -> tuple[dict[str, str], str]:
    """The node folder and its documents; answers the files and the primary handler's path."""
    node = f"node_{stem_text(request.node_name)}"
    root = "src/" + request.package_root.replace(".", "/")
    handlers = f"{request.package_root}.{node}.handlers"
    files: dict[str, str] = {f"{root}/{node}/__init__.py": f'{_SPDX}"""{node}."""\n'}
    routes: list[ModelFrameLayoutRoute] = []
    for member, declared in zip(written, request.members, strict=True):
        result = member.result
        file = f"handler_{member.stem}"
        files[f"{root}/{node}/handlers/{file}.py"] = member.files[result.handler_path]
        types = {
            name: dotted_module(item.path)
            for item in declared.layout.types_files
            for name in item.names
        }
        routes.append(
            ModelFrameLayoutRoute(
                operation=declared.operation,
                handler_class=member.handler_class,
                handler_module=f"{handlers}.{file}",
                request_name=result.request_model,
                request_module=types[result.request_model],
                result_name=result.result_model,
                result_module=types[result.result_model],
            )
        )
    ordered = sorted(routes, key=lambda route: natural_key(route.handler_module))
    imports = "".join(
        listed_import_text(route.handler_module, [route.handler_class])
        for route in ordered
    )
    names = sorted((route.handler_class for route in routes), key=import_key)
    exported = "__all__ = [" + ", ".join(f'"{name}"' for name in names) + "]"
    if len(names) > 1 and len(exported) > 88:
        lines = "".join(f'    "{name}",\n' for name in names)
        exported = f"__all__ = [\n{lines}]"
    files[f"{root}/{node}/handlers/__init__.py"] = (
        f'{_SPDX}"""Handlers of {node}."""\n\n{imports}\n{exported}\n'
    )
    documents = request.documents
    if documents is not None:
        main = routes[primary]
        contract = documents.contract
        dispatch = contract.runtime_dispatch
        if dispatch.on_demand is not None:
            command = dispatch.on_demand.command.replace(
                "{handler_module}", main.handler_module
            ).replace("{handler_class}", main.handler_class)
            on_demand = dispatch.on_demand.model_copy(update={"command": command})
            dispatch = dispatch.model_copy(update={"on_demand": on_demand})
            contract = contract.model_copy(update={"runtime_dispatch": dispatch})
        files.update(
            render_documents(
                documents.header,
                contract,
                documents.metadata,
                root_package=request.package_root,
                root=root,
                node=node,
                routes=routes,
                primary=primary,
                timeout_ms=documents.timeout_ms,
                ticket=documents.ticket,
                contract_name=contract.contract_name,
                node_name=contract.node_name,
                runtime_profiles=contract.runtime_profiles,
                metadata_header=documents.metadata_header,
                key_orders=documents.key_orders,
            )
        )
    return files, f"{root}/{node}/handlers/handler_{written[primary].stem}.py"


def join(request: ModelNodeFrameJoinRequest) -> ModelNodeFrameComputeResult:
    """The whole operation; ``join_same_path`` is its one decision."""
    try:
        primary = _check_request(request)
        written = _lay_out_members(request)
        _check_handlers(written)
        shared = _shared_files(request, written)
        docstrings = _docstrings(request, shared)
        _check_names(request, written, shared)
        owners = join_same_path(_parts(shared))
        if isinstance(owners, ModelFrameRefusal):
            return ModelNodeFrameComputeResult(refusals=(owners,))
        _check_existing(request, written, owners)
        files = _write_shared(
            owners,
            shared,
            docstrings,
            _bare_classes(request, shared),
            request.package_root.split(".")[0],
        )
        node_files, handler_path = _write_node(request, written, primary)
        files.update(node_files)
        folder = handler_path.rsplit("/", 2)[0]
        _decision_docstrings(request, written, folder, files)
        _one_name_per_line(request, files)
    except _JoinRefusedError as fault:
        return ModelNodeFrameComputeResult(refusals=(fault.refusal,))
    except LayoutRefusedError as fault:
        return ModelNodeFrameComputeResult(refusals=(fault.refusal,))
    return ModelNodeFrameComputeResult(
        files=tuple(
            ModelGeneratedFile(relative_path=path, content=files[path])
            for path in sorted(files)
        ),
        handler_path=handler_path,
        request_model=written[primary].result.request_model,
        result_model=written[primary].result.result_model,
        decisions=tuple(
            decision for member in written for decision in member.result.decisions
        ),
    )


class HandlerNodeFrameJoin:
    """COMPUTE: one node from an ordered list of layout requests."""

    handler_type: Literal["node_handler"] = "node_handler"
    handler_category: Literal["compute"] = "compute"

    def handle(self, request: ModelNodeFrameJoinRequest) -> ModelNodeFrameComputeResult:
        """Every member laid out, its handler moved into the node, its shared files joined; or one refusal."""
        return join(request)


__all__ = ["HandlerNodeFrameJoin", "join_same_path"]
