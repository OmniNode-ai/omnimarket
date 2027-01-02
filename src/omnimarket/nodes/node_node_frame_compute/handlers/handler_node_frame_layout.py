# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerNodeFrameLayout: write a node's frame at declared places (OMN-28771).

COMPUTE, in process: ``handle(ModelNodeFrameLayoutRequest) -> ModelNodeFrameComputeResult``, declared in the
contract under ``in_process_handlers``.
"""

from __future__ import annotations

import ast
import hashlib
import keyword
import sys
from collections.abc import Sequence
from typing import Literal, NoReturn

import yaml

from omnimarket.codegen.models import ModelGeneratedFile
from omnimarket.nodes.node_node_frame_compute.container.container_frame_compute import (
    FRAME_COMPUTE,
    import_key,
    import_table,
    natural_key,
    stem_text,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelFrameBody,
    ModelFrameRefusal,
    ModelNodeFrameComputeResult,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_join import (
    ModelFrameJoinContractFacts,
    ModelFrameJoinKeyOrder,
    ModelFrameJoinMetadata,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_layout import (
    ModelNodeFrameLayoutRequest,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_layout_documents import (
    ModelFrameLayoutContractFacts,
    ModelFrameLayoutMetadata,
    ModelFrameLayoutRoute,
)

_LINE = 88
ONE_IMPORT_TWO_NAMES = "one import under two names"


class LayoutRefusedError(Exception):
    """The one refusal that ends a layout; ``lay_out`` turns it into the result."""

    def __init__(self, refusal: ModelFrameRefusal) -> None:
        super().__init__(refusal.reason)
        self.refusal = refusal


def refuse(reason: str, parameter: str = "", method: str = "") -> NoReturn:
    """End the layout with one refusal naming the fault and the offender."""
    raise LayoutRefusedError(
        ModelFrameRefusal(method=method, parameter=parameter, reason=reason)
    )


def dotted_module(path: str) -> str:
    """The import path of a written file: its path without ``src/`` and ``.py``."""
    return path.removeprefix("src/").removesuffix(".py").replace("/", ".")


def import_bindings(
    layouts: Sequence[ModelNodeFrameLayoutRequest],
) -> list[tuple[int, str, str, str, bool]]:
    """Every (member, local name, module, original name, is existing) a member imports and uses, or takes.

    Read the original bindings before the layout redirects imports to their owners.
    """
    found: list[tuple[int, str, str, str, bool]] = []
    for number, layout in enumerate(layouts):
        frame = layout.frame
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
            for item in layout.existing
        )
    return found


def import_alias_conflict(
    locals_of: dict[tuple[str, str], tuple[str, int]],
    module: str,
    original: str,
    local: str,
    member: int,
) -> tuple[str, int] | None:
    """Remember the local name, or report the import and the first member that named it differently."""
    previous, first = locals_of.setdefault((module, original), (local, member))
    if previous == local:
        return None
    return (f"{module}.{original}" if module else original), first


def import_text(entries: Sequence[tuple[str, str, str]], top: str) -> str:
    """The import statements of one written module, without the ``__future__`` line, ending in one newline.

    Each entry is (module, name, alias). Module "" means ``import name``; otherwise ``from module import name``;
    a non-empty alias adds ``as alias``. A repeated entry counts once. One ``from`` statement per module for the
    names without alias; an aliased name has its own statement. Statements are grouped: standard library
    (the first part of the module is in ``sys.stdlib_module_names``), then other packages, then the package
    ``top`` (first part equals ``top``). Groups that are not empty are separated by one empty line. Within a
    group ``import`` statements stand before ``from`` statements, and modules are in the order of
    ``natural_key(module)``. The names of one statement are in the order of ``import_key(name)``. A statement of
    at most 88 characters is one line ``from m import A, B``; a longer one is ``from m import (``, one line per
    name indented four blanks with a trailing comma, then ``)``. No entries gives "".
    """
    seen: set[tuple[str, str, str]] = set()
    unique: list[tuple[str, str, str]] = []
    for entry in entries:
        if entry not in seen:
            seen.add(entry)
            unique.append(entry)
    if not unique:
        return ""

    def group_of(module: str, name: str) -> int:
        first = (module or name).split(".")[0]
        if first in sys.stdlib_module_names:
            return 0
        if first == top:
            return 2
        return 1

    groups: list[list[str]] = [[], [], []]

    for group_index in range(3):
        group_entries = [e for e in unique if group_of(e[0], e[1]) == group_index]

        plain_imports = sorted(
            (e for e in group_entries if e[0] == ""),
            key=lambda e: natural_key(e[1]),
        )
        for _, name, alias in plain_imports:
            groups[group_index].append(
                f"import {name} as {alias}" if alias else f"import {name}"
            )

        from_modules: dict[str, list[tuple[str, str]]] = {}
        for module, name, alias in group_entries:
            if module:
                from_modules.setdefault(module, []).append((name, alias))

        for module in sorted(from_modules, key=natural_key):
            items = from_modules[module]
            unaliased = sorted((n for n, a in items if not a), key=import_key)
            aliased = sorted(
                (item for item in items if item[1]),
                key=lambda item: import_key(item[0]),
            )
            statements: list[list[tuple[str, str]]] = []
            if unaliased:
                statements.append([(n, "") for n in unaliased])
            statements.extend([item] for item in aliased)
            for stmt in statements:
                parts = [f"{n} as {a}" if a else n for n, a in stmt]
                one_line = f"from {module} import {', '.join(parts)}"
                if len(one_line) <= _LINE:
                    groups[group_index].append(one_line)
                else:
                    lines = [f"from {module} import ("]
                    lines.extend(f"    {part}," for part in parts)
                    lines.append(")")
                    groups[group_index].append("\n".join(lines))

    non_empty = ["\n".join(g) for g in groups if g]
    return "\n\n".join(non_empty) + "\n"


def module_text(spdx: str, docstring: str, imports: str, body: str) -> str:
    """One written Python module as text.

    It is: ``spdx`` (the two comment lines, already ending in a newline), then the docstring between three double
    quotes on one line, an empty line, ``from __future__ import annotations``, an empty line, ``imports``
    (ends in one newline), two empty lines, then ``body`` with exactly one newline at the end. When ``imports``
    is "" the two empty lines follow the ``__future__`` line directly.
    """
    body = body.rstrip("\n") + "\n"
    if imports == "":
        return (
            spdx
            + f'"""{docstring}"""\n'
            + "\n"
            + "from __future__ import annotations\n"
            + "\n\n"
            + body
        )
    return (
        spdx
        + f'"""{docstring}"""\n'
        + "\n"
        + "from __future__ import annotations\n"
        + "\n"
        + imports
        + "\n\n"
        + body
    )


def check_text(docstring: str, offender: str) -> None:
    """A declared docstring must be non-blank, without three double quotes, without a backslash and without a
    trailing double quote, and hold no NUL character. Otherwise ``refuse`` with a reason and ``parameter=offender``.
    """
    if "\0" in docstring:
        refuse("docstring must not contain a NUL character", parameter=offender)
    if not docstring.strip():
        refuse("docstring must be non-blank", parameter=offender)
    if '"""' in docstring:
        refuse("docstring must not contain three double quotes", parameter=offender)
    if "\\" in docstring:
        refuse("docstring must not contain a backslash", parameter=offender)
    if docstring.rstrip().endswith('"'):
        refuse("docstring must not end with a double quote", parameter=offender)


def yaml_text(header: Sequence[str], data: dict[str, object]) -> str:
    """One written YAML document.

    First every line of ``header`` as ``# <line>`` with trailing blanks removed (an empty line gives ``#``), each
    ending in a newline. Then ``yaml.dump`` of ``data`` with ``sort_keys=False``, no line wrapping
    (``width=sys.maxsize``), block style, and list items indented under their key (a ``yaml.SafeDumper``
    subclass whose ``increase_indent`` never is indentless). ``data`` holds only dicts, lists, strings, numbers
    and booleans.
    """

    class _Dumper(yaml.SafeDumper):
        def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
            super().increase_indent(flow, False)

    parts = []
    for line in header:
        stripped = line.rstrip()
        parts.append(f"# {stripped}\n" if stripped else "#\n")
    parts.append(
        yaml.dump(
            data,
            Dumper=_Dumper,
            sort_keys=False,
            width=sys.maxsize,
            default_flow_style=False,
        )
    )
    return "".join(parts)


def check_body_digests(
    request: ModelNodeFrameLayoutRequest, frame: ModelNodeFrameComputeResult
) -> None:
    """DIGESTS. ``request.body_digests`` names each body of ``request.frame.bodies`` exactly once and nothing else,
    and each value is the SHA-256 of that body's UTF-8 ``source``. Every decision of ``frame.decisions`` has a
    body in ``request.frame.bodies``; a request without a body for every decision is refused.

    Each fault is refused with ``method`` set to the offending body or decision name.
    """
    bodies = request.frame.bodies
    digests = request.body_digests

    body_by_name: dict[str, ModelFrameBody] = {}
    for body in bodies:
        if body.name in body_by_name:
            refuse("duplicate body", method=body.name)
        body_by_name[body.name] = body

    seen: set[str] = set()
    for digest in digests:
        if digest.name in seen:
            refuse("duplicate body digest", method=digest.name)
        seen.add(digest.name)
        if digest.name not in body_by_name:
            refuse("body digest for unknown body", method=digest.name)
        expected = hashlib.sha256(
            body_by_name[digest.name].source.encode("utf-8")
        ).hexdigest()
        if digest.sha256 != expected:
            refuse("body digest mismatch", method=digest.name)

    for body in bodies:
        if body.name not in seen:
            refuse("missing body digest", method=body.name)

    for decision in frame.decisions:
        if decision.name not in body_by_name:
            refuse("decision without body", method=decision.name)


def read_frame_types(
    frame: ModelNodeFrameComputeResult, complete: dict[str, str]
) -> tuple[str, dict[str, ast.ClassDef], dict[str, str], set[str]]:
    """Read the frame's models module, ``complete[frame.models_path]``, with ``ast``; nothing is imported or run.

    Answer (models_source, classes, origins, enums):
    ``classes`` maps each top-level class name to its ``ast.ClassDef``, in source order. Every one is a TYPE.
    ``origins`` maps each name a top-level ``from m import n`` of that module binds (not ``__future__``) to ``m``;
    it also holds "Field" -> "pydantic".
    ``enums`` holds the names of the classes with a base named ``StrEnum``.
    """
    models_source = complete[frame.models_path]
    tree = ast.parse(models_source)
    classes: dict[str, ast.ClassDef] = {}
    origins: dict[str, str] = {}
    enums: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            classes[node.name] = node
            for base in node.bases:
                base_name = None
                if isinstance(base, ast.Name):
                    base_name = base.id
                elif isinstance(base, ast.Attribute):
                    base_name = base.attr
                if base_name == "StrEnum":
                    enums.add(node.name)
                    break
        elif isinstance(node, ast.ImportFrom):
            if node.module == "__future__":
                continue
            module = node.module or ""
            for alias in node.names:
                if alias.name == "*":
                    continue
                origins[alias.asname or alias.name] = module
    origins["Field"] = "pydantic"
    return models_source, classes, origins, enums


def check_existing_names(
    request: ModelNodeFrameLayoutRequest,
    classes: dict[str, ast.ClassDef],
    enums: set[str],
) -> dict[str, str]:
    """OWNERS, the ``existing`` list. Every entry of ``request.existing`` is an enum of the frame (its name is in
    ``enums``) or the ``constant`` of an entry of ``request.aliases``; its name is a Python identifier and no
    Python keyword. Any other entry, and a name twice, is refused with ``parameter`` set to the name.

    Answer name -> module of every entry, in request order. ``classes`` holds every TYPE of the frame.
    """
    alias_constants = {alias.constant for alias in request.aliases}
    result: dict[str, str] = {}
    for entry in request.existing:
        name = entry.name
        if name in result:
            refuse("duplicate existing name", parameter=name)
        if not name.isidentifier():
            refuse("existing name is not a Python identifier", parameter=name)
        if keyword.iskeyword(name):
            refuse("existing name is a Python keyword", parameter=name)
        if name not in enums and name not in alias_constants:
            refuse(
                "existing name is neither an enum nor an alias constant", parameter=name
            )
        result[name] = entry.module
    return result


def check_places(request: ModelNodeFrameLayoutRequest, top: str, root: str) -> None:
    """PLACES. Every ``path`` of ``request.types_files`` and ``request.protocol_files`` is a normalized relative
    POSIX path "src/<top>/.../<name>.py" with at least those three parts, every part (with ".py" removed from the
    last) a Python identifier; so no "..", no empty part, no backslash, no leading "/". <name> is not
    ``__init__``: a package file exists already. No path lies under the source root ``root`` (for example
    "src/pkg/nodes"). No two of all these files share a path. Refused with ``parameter`` set to the path.

    ``existing[].module`` of the request is a dotted module path of identifiers; refused with ``parameter`` set
    to the entry's name.
    """
    seen: set[str] = set()
    normalized_root = root.rstrip("/") if root else ""
    places = [entry.path for entry in request.types_files]
    places += [entry.path for entry in request.protocol_files]
    for path in places:
        if not path or "\\" in path or path.startswith("/"):
            refuse("path is not a normalized relative POSIX path", parameter=path)
        parts = path.split("/")
        if len(parts) < 3 or any(part == "" for part in parts):
            refuse("path is not a normalized relative POSIX path", parameter=path)
        if parts[0] != "src" or parts[1] != top:
            refuse("path is not under src/<top>", parameter=path)
        if not parts[-1].endswith(".py"):
            refuse("path does not end in .py", parameter=path)
        stem = parts[-1][:-3]
        if stem == "__init__":
            refuse("path must not be __init__.py", parameter=path)
        for part in (*parts[1:-1], stem):
            if not part.isidentifier() or keyword.iskeyword(part):
                refuse("path part is not a Python identifier", parameter=path)
        if normalized_root and (
            path == normalized_root or path.startswith(normalized_root + "/")
        ):
            refuse("path lies under the source root", parameter=path)
        if path in seen:
            refuse("duplicate path", parameter=path)
        seen.add(path)
    for entry in request.existing:
        module = entry.module
        if not module or any(
            not part.isidentifier() or keyword.iskeyword(part)
            for part in module.split(".")
        ):
            refuse("module is not a dotted path of identifiers", parameter=entry.name)


def read_owners(
    request: ModelNodeFrameLayoutRequest,
    classes: dict[str, ast.ClassDef],
    existing: dict[str, str],
) -> dict[str, str]:
    """OWNERS. Every TYPE (every key of ``classes``) has exactly one owner: one place in one
    ``request.types_files[].names``, or, for an enum only, one entry of ``existing`` (name -> module; already
    checked to hold no record). No owner, two owners (also twice in one file), or a listed name that is not a
    TYPE is refused with ``parameter`` set to the name.

    Answer TYPE name -> path of its types file, for the TYPES that stand in a types file.
    """
    owners: dict[str, str] = {}
    for types_file in request.types_files:
        for name in types_file.names:
            if name not in classes:
                refuse("listed name is not a TYPE", parameter=name)
            if name in owners or name in existing:
                refuse("TYPE has two owners", parameter=name)
            owners[name] = types_file.path
    for name in classes:
        if name in owners:
            continue
        if name in existing:
            node = classes[name]
            is_enum = False
            for base in node.bases:
                base_name = ""
                if isinstance(base, ast.Name):
                    base_name = base.id
                elif isinstance(base, ast.Attribute):
                    base_name = base.attr
                elif isinstance(base, ast.Subscript):
                    value = base.value
                    if isinstance(value, ast.Name):
                        base_name = value.id
                    elif isinstance(value, ast.Attribute):
                        base_name = value.attr
                if "Enum" in base_name:
                    is_enum = True
                    break
            if is_enum:
                continue
            refuse("TYPE has no owner", parameter=name)
        else:
            refuse("TYPE has no owner", parameter=name)
    return owners


def read_aliases(
    request: ModelNodeFrameLayoutRequest,
    classes: dict[str, ast.ClassDef],
    enums: set[str],
    owner: dict[str, str],
    existing: dict[str, str],
) -> dict[tuple[str, str], str]:
    """OWNERS, the aliases. Every alias of ``request.aliases`` names a record of a types file (a key of ``owner``
    that is not in ``enums``; else refused with ``parameter`` = the record) and one of its fields (the target name
    of an ``ast.AnnAssign`` of the class body; else ``parameter`` = the field), each (record, field) once
    (else ``parameter`` = the field), and its ``constant`` is a key of ``existing`` (else ``parameter`` = the
    constant).

    Answer (record, field) -> constant.
    """
    result: dict[tuple[str, str], str] = {}
    for alias in request.aliases:
        record = alias.record
        field = alias.field
        constant = alias.constant
        if record not in owner or record in enums:
            refuse("alias record is not a record of a types file", parameter=record)
        class_def = classes.get(record)
        if class_def is None:
            refuse("alias record is not a record of a types file", parameter=record)
        fields: set[str] = set()
        for stmt in class_def.body:
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                fields.add(stmt.target.id)
        if field not in fields:
            refuse("alias field is not a field of the record", parameter=field)
        key = (record, field)
        if key in result:
            refuse("duplicate alias for record field", parameter=field)
        if constant not in existing:
            refuse("alias constant is not an existing name", parameter=constant)
        result[key] = constant
    return result


def check_handler_owner(
    request: ModelNodeFrameLayoutRequest,
    handler_class: str,
    classes: dict[str, ast.ClassDef],
    existing: dict[str, str],
) -> None:
    """``request.handler_exports`` is exactly ``(handler_class,)``, else refused with ``parameter="handler_exports"``.
    Every protocol file's ``handler_class`` is ``handler_class`` (else ``parameter`` = the protocol file's name).
    Every protocol name is a Python identifier and no keyword, differs from every other protocol name, from every
    TYPE (key of ``classes``) and from every existing name (else ``parameter`` = the protocol name).
    Docstrings are checked with ``check_text(docstring, offender)``: the docstring of each types file and each
    protocol file with offender = its path, each ``class_docstring`` with offender = the protocol name.
    """
    if request.handler_exports != (handler_class,):
        refuse(
            "handler_exports must be exactly the handler class",
            parameter="handler_exports",
        )

    for protocol_file in request.protocol_files:
        if protocol_file.handler_class != handler_class:
            refuse(
                "protocol file handler_class must be the handler class",
                parameter=protocol_file.name,
            )

    seen: set[str] = set()
    for protocol_file in request.protocol_files:
        name = protocol_file.name
        if not name.isidentifier() or keyword.iskeyword(name):
            refuse(
                "protocol name must be a Python identifier and no keyword",
                parameter=name,
            )
        if name in seen:
            refuse(
                "protocol name must differ from every other protocol name",
                parameter=name,
            )
        if name in classes:
            refuse("protocol name must differ from every type", parameter=name)
        if name in existing:
            refuse("protocol name must differ from every existing name", parameter=name)
        seen.add(name)

    for types_file in request.types_files:
        check_text(types_file.docstring, types_file.path)
    for protocol_file in request.protocol_files:
        check_text(protocol_file.docstring, protocol_file.path)
        check_text(protocol_file.class_docstring, protocol_file.name)


def write_types_files(
    request: ModelNodeFrameLayoutRequest,
    models_source: str,
    classes: dict[str, ast.ClassDef],
    owner: dict[str, str],
    existing: dict[str, str],
    origins: dict[str, str],
    aliases: dict[tuple[str, str], str],
    used: set[str],
    top: str,
) -> tuple[dict[str, str], dict[str, set[str]]]:
    """Write each file of ``request.types_files``; answer (path -> content, path -> paths it imports from).

    The content is ``module_text(spdx, file.docstring, import_text(entries, top), body)`` with ``spdx`` the first
    two lines of ``models_source`` with their newlines. ``body`` is the classes of ``file.names`` in that order,
    with two empty lines between. Each class is the text the frame wrote for it, the lines
    ``lineno`` .. ``end_lineno`` of ``models_source``, unchanged, except an aliased field.

    An aliased field line "    x: T" ((class, field) in ``aliases``, giving CONSTANT) becomes
    "    x: T = Field(serialization_alias=CONSTANT)", or "    x: T = Field(D, serialization_alias=CONSTANT)" when
    the field has a default D. T and D are the source text of the annotation and value
    (``ast.get_source_segment``). When that line is longer than 88 characters it is written "    x: T = Field(",
    then the arguments on one line indented eight blanks, then "    )"; when that argument line is still longer
    than 88, one argument per line indented eight blanks, each with a trailing comma.

    A file imports exactly the names its classes use (every ``ast.Name`` id of the class) and does not define,
    plus "Field" and CONSTANT for an aliased field. A name that is a key of ``existing`` comes from
    ``existing[name]`` and is added to ``used``. A TYPE with an owner other than this file comes from
    ``dotted_module(owner[name])``. A name in ``origins`` that is no TYPE comes from ``origins[name]``. Any other
    name (a builtin, or a TYPE of this file) is not imported. Entries of ``import_text`` are (module, name, "").

    ORDER. A types file may not name, in a field, a TYPE of its own file that stands after it: refuse with
    ``parameter`` = that TYPE's name.

    The second answer maps each types file path to the set of the OTHER types file paths it imports a TYPE from.
    """
    source_lines = models_source.splitlines()
    spdx = "".join(models_source.splitlines(True)[:2])
    contents: dict[str, str] = {}
    dependencies: dict[str, set[str]] = {}

    for file in request.types_files:
        defined = set(file.names)
        position = {name: idx for idx, name in enumerate(file.names)}

        # ORDER check and collect aliased fields per class.
        aliased_by_class: dict[str, dict[str, ast.AnnAssign]] = {}
        for idx, class_name in enumerate(file.names):
            cls = classes[class_name]
            aliased_by_class[class_name] = {}
            for stmt in cls.body:
                if not isinstance(stmt, ast.AnnAssign):
                    continue
                if isinstance(stmt.target, ast.Name):
                    key = (class_name, stmt.target.id)
                    if key in aliases:
                        aliased_by_class[class_name][stmt.target.id] = stmt
                # Forward-reference check on the field annotation.
                for node in ast.walk(stmt.annotation):
                    if (
                        isinstance(node, ast.Name)
                        and node.id in owner
                        and owner[node.id] == file.path
                        and position.get(node.id, -1) > idx
                    ):
                        refuse(
                            f"forward reference to {node.id} in the same types file",
                            parameter=node.id,
                        )

        class_texts: list[str] = []
        for class_name in file.names:
            cls = classes[class_name]
            last_line = cls.end_lineno or cls.lineno
            segment = source_lines[cls.lineno - 1 : last_line]
            # Replace aliased field lines.
            replacements: dict[int, str] = {}
            for field_name, stmt in aliased_by_class[class_name].items():
                constant = aliases[(class_name, field_name)]
                annotation = (
                    ast.get_source_segment(models_source, stmt.annotation) or ""
                )
                args: list[str] = []
                if stmt.value is not None:
                    default = ast.get_source_segment(models_source, stmt.value) or ""
                    args.append(default)
                args.append(f"serialization_alias={constant}")
                single = f"    {field_name}: {annotation} = Field({', '.join(args)})"
                if len(single) <= _LINE:
                    replacements[stmt.lineno] = single
                else:
                    arg_line = f"        {', '.join(args)}"
                    if len(arg_line) <= _LINE:
                        replacements[stmt.lineno] = (
                            f"    {field_name}: {annotation} = Field(\n{arg_line}\n    )"
                        )
                    else:
                        inner = "\n".join(f"        {arg}," for arg in args)
                        replacements[stmt.lineno] = (
                            f"    {field_name}: {annotation} = Field(\n{inner}\n    )"
                        )
            new_segment: list[str] = []
            for line_no, line in zip(
                range(cls.lineno, last_line + 1), segment, strict=True
            ):
                if line_no in replacements:
                    new_segment.append(replacements[line_no])
                else:
                    new_segment.append(line)
            class_texts.append("\n".join(new_segment))

        body = "\n\n\n".join(class_texts)

        # Imports: every ast.Name id used by the file's classes, plus Field/CONSTANT.
        used_names: set[str] = set()
        for class_name in file.names:
            for node in ast.walk(classes[class_name]):
                if isinstance(node, ast.Name):
                    used_names.add(node.id)
        aliased_constants: list[str] = []
        for class_name in file.names:
            for field_name in aliased_by_class[class_name]:
                constant = aliases[(class_name, field_name)]
                if constant not in aliased_constants:
                    aliased_constants.append(constant)
        if aliased_constants:
            used_names.add("Field")
            used_names.update(aliased_constants)

        entries: list[tuple[str, str, str]] = []
        deps: set[str] = set()
        for name in used_names:
            if name in defined:
                continue
            if name in existing:
                entries.append((existing[name], name, ""))
                used.add(name)
            elif name in owner and owner[name] != file.path:
                entries.append((dotted_module(owner[name]), name, ""))
                deps.add(owner[name])
            elif name in origins:
                entries.append((origins[name], name, ""))
            # else: builtin or TYPE of this file -> not imported

        contents[file.path] = module_text(
            spdx, file.docstring, import_text(entries, top), body
        )
        dependencies[file.path] = deps

    return contents, dependencies


def check_no_import_cycle(edges: dict[str, set[str]]) -> None:
    """CYCLES. ``edges`` maps each types file path to the types file paths it imports from. The imports between
    the types files may not form a cycle of any length; a cycle is refused with ``parameter="types_files"``.
    """
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> None:
        visiting.add(node)
        for target in edges.get(node, set()):
            if target in visiting:
                refuse("import cycle detected", parameter="types_files")
            if target not in visited:
                visit(target)
        visiting.remove(node)
        visited.add(node)

    for node in edges:
        if node not in visited:
            visit(node)


def read_handler_signature(
    complete: dict[str, str], node: str, stem: str, handler_class: str
) -> tuple[str, str, ast.Module, str, str]:
    """Answer (handler_path, handler_source, handler_tree, request_type, result_type).

    ``handler_path`` is "<node>/handlers/handler_<stem>.py", ``handler_source`` is ``complete[handler_path]``,
    ``handler_tree`` its ``ast.parse``. ``request_type`` and ``result_type`` are the ``ast.unparse`` text of the
    annotation of the parameter ``request`` and of the return annotation of the method ``handle`` of the
    top-level class named ``handler_class``.
    """
    handler_path = f"{node}/handlers/handler_{stem}.py"
    handler_source = complete[handler_path]
    handler_tree = ast.parse(handler_source)
    for node_def in handler_tree.body:
        if isinstance(node_def, ast.ClassDef) and node_def.name == handler_class:
            for item in node_def.body:
                if (
                    isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and item.name == "handle"
                ):
                    request_type = ""
                    for arg in item.args.args + item.args.kwonlyargs:
                        if arg.arg == "request" and arg.annotation is not None:
                            request_type = ast.unparse(arg.annotation)
                            break
                    result_type = (
                        ast.unparse(item.returns) if item.returns is not None else ""
                    )
                    return (
                        handler_path,
                        handler_source,
                        handler_tree,
                        request_type,
                        result_type,
                    )
    raise ValueError(handler_class)


def write_protocol_files(
    request: ModelNodeFrameLayoutRequest,
    request_type: str,
    result_type: str,
    existing: dict[str, str],
    owner: dict[str, str],
    origins: dict[str, str],
    used: set[str],
    top: str,
) -> dict[str, str]:
    """Write each file of ``request.protocol_files``; answer path -> content.

    The content is ``module_text(spdx, file.docstring, imports, body)``. ``spdx`` is the two lines
    "# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc." and "# SPDX-License-Identifier: MIT", each with a newline.
    The imports are ``import_text`` of entries (module, name, ""): ``typing`` supplies Protocol and, when
    ``file.runtime_checkable``, runtime_checkable; ``request_type`` and ``result_type`` come from their owners:
    a name that is a key of ``existing`` from ``existing[name]`` (and is added to ``used``), a key of ``owner``
    from ``dotted_module(owner[name])``, else a key of ``origins`` from ``origins[name]``.

    ``body`` is: "@runtime_checkable" (only when declared), "class <name>(Protocol):", the class docstring
    between three double quotes indented four blanks, an empty line, and
    "    def handle(self, request: <request_type>) -> <result_type>: ...". A line longer than 88 characters is
    written as three lines "    def handle(", "        self, request: <request_type>",
    "    ) -> <result_type>: ..."; when the middle line is still longer than 88 it is the two lines
    "        self," and "        request: <request_type>,".
    """
    spdx = "# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.\n# SPDX-License-Identifier: MIT\n"
    result: dict[str, str] = {}
    for file in request.protocol_files:
        entries: list[tuple[str, str, str]] = [("typing", "Protocol", "")]
        if file.runtime_checkable:
            entries.append(("typing", "runtime_checkable", ""))
        for name in (request_type, result_type):
            if name in existing:
                entries.append((existing[name], name, ""))
                used.add(name)
            elif name in owner:
                entries.append((dotted_module(owner[name]), name, ""))
            else:
                entries.append((origins[name], name, ""))
        imports = import_text(entries, top)
        single = f"    def handle(self, request: {request_type}) -> {result_type}: ..."
        if len(single) <= _LINE:
            handle_lines = [single]
        else:
            middle = f"        self, request: {request_type}"
            if len(middle) <= _LINE:
                handle_lines = [
                    "    def handle(",
                    middle,
                    f"    ) -> {result_type}: ...",
                ]
            else:
                handle_lines = [
                    "    def handle(",
                    "        self,",
                    f"        request: {request_type},",
                    f"    ) -> {result_type}: ...",
                ]
        body_lines: list[str] = []
        if file.runtime_checkable:
            body_lines.append("@runtime_checkable")
        body_lines.append(f"class {file.name}(Protocol):")
        body_lines.append(f'    """{file.class_docstring}"""')
        body_lines.append("")
        body_lines.extend(handle_lines)
        body = "\n".join(body_lines)
        result[file.path] = module_text(spdx, file.docstring, imports, body)
    return result


def write_node_files(
    frame: ModelNodeFrameComputeResult,
    complete: dict[str, str],
    node: str,
    root: str,
    handler_path: str,
    handler_source: str,
    handler_tree: ast.Module,
    existing: dict[str, str],
    owner: dict[str, str],
    origins: dict[str, str],
    used: set[str],
    top: str,
) -> dict[str, str]:
    """Answer path -> content of the three node files; every key is "<root>/<relative path>".

    "<node>/__init__.py" and "<node>/handlers/__init__.py" are exactly as the frame wrote them (``complete``).
    ``handler_path`` (relative, like the keys of ``complete``) is ``handler_source`` in which every import of a
    TYPE or of an enum of ``existing`` takes it from its owner; all other imports and every other byte stay.
    For that, take every top-level ``ast.Import`` and ``ast.ImportFrom`` of ``handler_tree`` except
    ``from __future__``; make one entry (module, name, alias or "") per imported name (module "" for ``import x``).
    For a ``from`` import whose name is a key of ``existing``, the module becomes ``existing[name]`` and the name
    is added to ``used``; else if it is a key of ``owner`` the module becomes ``dotted_module(owner[name])``;
    else the module stays. ``import_text(entries, top)`` replaces the lines from the first of those import
    statements through the last line of the last of them; everything before and after stays byte for byte.
    """
    entries: list[tuple[str, str, str]] = []
    first_lineno: int | None = None
    last_end_lineno: int | None = None
    for stmt in handler_tree.body:
        if isinstance(stmt, ast.Import):
            if first_lineno is None:
                first_lineno = stmt.lineno
            last_end_lineno = stmt.end_lineno
            for alias in stmt.names:
                entries.append(("", alias.name, alias.asname or ""))
        elif isinstance(stmt, ast.ImportFrom):
            if stmt.module == "__future__":
                continue
            if first_lineno is None:
                first_lineno = stmt.lineno
            last_end_lineno = stmt.end_lineno
            base_module = stmt.module or ""
            for alias in stmt.names:
                module = base_module
                if alias.name in existing:
                    module = existing[alias.name]
                    used.add(alias.name)
                elif alias.name in owner:
                    module = dotted_module(owner[alias.name])
                entries.append((module, alias.name, alias.asname or ""))
    if first_lineno is None or last_end_lineno is None:
        new_handler_source = handler_source
    else:
        lines = handler_source.splitlines(True)
        replacement = import_text(entries, top)
        new_handler_source = (
            "".join(lines[: first_lineno - 1])
            + replacement
            + "".join(lines[last_end_lineno:])
        )
    return {
        f"{root}/{node}/__init__.py": complete[f"{node}/__init__.py"],
        f"{root}/{node}/handlers/__init__.py": complete[f"{node}/handlers/__init__.py"],
        f"{root}/{handler_path}": new_handler_source,
    }


def check_existing_used(existing: dict[str, str], used: set[str]) -> None:
    """IMPORTS. An ``existing`` name that no written file uses (not in ``used``) is refused with ``parameter`` set
    to the name.
    """
    for name in existing:
        if name not in used:
            refuse("existing import is not used", parameter=name)


def write_documents(
    request: ModelNodeFrameLayoutRequest,
    root_package: str,
    root: str,
    node: str,
    stem: str,
    handler_class: str,
    owner: dict[str, str],
    request_type: str,
    result_type: str,
) -> dict[str, str]:
    """DOCUMENTS. Every line of ``documents.header`` is one line of printable characters or tabs, else refused with
    ``parameter="documents.header"``. Answer {} when ``request.documents`` is None; else "<root>/<node>/contract.yaml" and
    "<root>/<node>/metadata.yaml", each written with ``yaml_text(request.documents.header, data)``.

    Names and modules of the models are the handler's input and output TYPE (``request_type``, ``result_type``)
    and their owner modules ``dotted_module(owner[type])``. The handler module is
    "<root_package>.<node>.handlers.handler_<stem>". Values named ``c.x`` come from ``request.documents.contract``
    and ``m.x`` from ``request.documents.metadata``; a nested model is written as ``model_dump(mode="json")``.

    contract.yaml, in this key order: name, contract_name, node_name (all ``node``), lifecycle, node_type,
    contract_version, node_version, description (all c), input_model {name, module, description:
    c.input_description}, output_model {name, module, description: c.output_description},
    handler {module, class, input_model: "<module>.<name>", output_model: "<module>.<name>"},
    handler_routing {routing_strategy: c.routing_strategy, default_handler: "<handler module>:<handler_class>",
    handlers: [{operation: c.operation, handler: {name: handler_class, module: handler module},
    input_model: "<module>.<name>", output_model: "<module>.<name>"}]}, descriptor, runtime_dispatch, event_bus,
    replay, metadata (all c).

    metadata.yaml, in this key order: name (``node``), version, description, omnibase_core_compat (m),
    entry_points {"onex.nodes": {node: "<root_package>.<node>"}}, then capabilities, dependencies, authors,
    license, tags, pack, display_name, node_role (all m).
    """
    if request.documents is None:
        return {}
    route = ModelFrameLayoutRoute(
        operation=request.documents.contract.operation,
        handler_class=handler_class,
        handler_module=f"{root_package}.{node}.handlers.handler_{stem}",
        request_name=request_type,
        request_module=dotted_module(owner[request_type]),
        result_name=result_type,
        result_module=dotted_module(owner[result_type]),
    )
    return render_documents(
        request.documents.header,
        request.documents.contract,
        request.documents.metadata,
        root_package=root_package,
        root=root,
        node=node,
        routes=(route,),
        primary=0,
        timeout_ms=None,
        ticket=None,
        contract_name=node,
        node_name=node,
        runtime_profiles=None,
        metadata_header=request.documents.header,
        key_orders=(),
    )


def order_keys(
    name: str,
    data: dict[str, object],
    orders: Sequence[ModelFrameJoinKeyOrder],
) -> dict[str, object]:
    """``data`` of the document ``name`` with the keys of each declared mapping in the declared order.

    A declared order holds exactly the written keys, each once. No key is added and none is dropped.
    """
    seen: set[str] = set()
    for order in orders:
        if order.document != name:
            continue
        place = f"{name}: {order.path}" if order.path else name
        if order.path in seen:
            refuse("two key orders for one place", place)
        seen.add(order.path)
        found: object = data
        for key in order.path.split(".") if order.path else ():
            found = found.get(key) if isinstance(found, dict) else None
        if not isinstance(found, dict):
            refuse("a key order for a place that holds no mapping", place)
        if sorted(order.keys) != sorted(found):
            refuse("a key order that is not exactly the written keys", place)
        kept = {key: found.pop(key) for key in order.keys}
        found.update(kept)
    return data


def render_documents(
    header: Sequence[str],
    c: ModelFrameLayoutContractFacts | ModelFrameJoinContractFacts,
    m: ModelFrameLayoutMetadata | ModelFrameJoinMetadata,
    *,
    root_package: str,
    root: str,
    node: str,
    routes: Sequence[ModelFrameLayoutRoute],
    primary: int,
    timeout_ms: int | None,
    ticket: str | None,
    contract_name: str | None,
    node_name: str | None,
    runtime_profiles: tuple[str, ...] | None,
    metadata_header: Sequence[str],
    key_orders: Sequence[ModelFrameJoinKeyOrder],
) -> dict[str, str]:
    """contract.yaml and metadata.yaml of one node, as ``write_documents`` orders them.

    ``routes`` are written in their order under handler_routing.handlers. The top-level input_model, output_model
    and handler and the default handler are those of ``routes[primary]``. ``timeout_ms``, when not None, is the last
    key of the descriptor; ``ticket``, when not None, is the last key of the contract's metadata.

    A null value, given here or in ``c`` or ``m``, means that its key is not written; an empty list or map is
    written empty. The root keys ``contract_name``, ``node_name`` and ``runtime_profiles`` are the arguments of
    those names. ``header`` belongs to contract.yaml, ``metadata_header`` to metadata.yaml, and ``key_orders``
    are applied by ``order_keys``.
    """
    for place, lines in (
        ("documents.header", header),
        ("documents.metadata_header", metadata_header),
    ):
        for line in lines:
            if not all(char.isprintable() or char == "\t" for char in line.rstrip()):
                refuse("a header line must be one printable line", place)
    main = routes[primary]
    facts = c.model_dump(mode="json", exclude_none=True)
    descriptor = facts["descriptor"]
    if timeout_ms is not None:
        descriptor["timeout_ms"] = timeout_ms
    contract_metadata = facts["metadata"]
    if ticket is not None:
        contract_metadata["ticket"] = ticket
    handlers: list[dict[str, object]] = [
        {
            "operation": route.operation,
            "handler": {
                "name": route.handler_class,
                "module": route.handler_module,
            },
            "input_model": f"{route.request_module}.{route.request_name}",
            "output_model": f"{route.result_module}.{route.result_name}",
        }
        for route in routes
    ]
    contract_data: dict[str, object] = {
        "name": node,
        "contract_name": contract_name,
        "node_name": node_name,
        "lifecycle": c.lifecycle,
        "node_type": c.node_type,
        "runtime_profiles": None
        if runtime_profiles is None
        else list(runtime_profiles),
        "contract_version": c.contract_version.model_dump(mode="json"),
        "node_version": c.node_version.model_dump(mode="json"),
        "description": c.description,
        "input_model": {
            "name": main.request_name,
            "module": main.request_module,
            "description": c.input_description,
        },
        "output_model": {
            "name": main.result_name,
            "module": main.result_module,
            "description": c.output_description,
        },
        "handler": {
            "module": main.handler_module,
            "class": main.handler_class,
            "input_model": f"{main.request_module}.{main.request_name}",
            "output_model": f"{main.result_module}.{main.result_name}",
        },
        "handler_routing": {
            "routing_strategy": c.routing_strategy,
            "default_handler": f"{main.handler_module}:{main.handler_class}",
            "handlers": handlers,
        },
        "descriptor": descriptor,
        "runtime_dispatch": facts["runtime_dispatch"],
        "event_bus": facts["event_bus"],
        "replay": facts.get("replay"),
        "metadata": contract_metadata,
    }
    metadata_data: dict[str, object] = {
        "name": node,
        "version": m.version,
        "description": m.description,
        "omnibase_core_compat": m.omnibase_core_compat,
        "entry_points": {
            "onex.nodes": {
                node: f"{root_package}.{node}",
            }
        },
        "capabilities": m.capabilities.model_dump(mode="json"),
        "dependencies": m.dependencies,
        "authors": m.authors,
        "license": m.license,
        "tags": m.tags,
        "pack": m.pack,
        "display_name": m.display_name,
        "node_role": m.node_role,
    }
    documents: dict[str, str] = {}
    for name, lines, data in (
        ("contract.yaml", header, contract_data),
        ("metadata.yaml", metadata_header, metadata_data),
    ):
        written = {key: value for key, value in data.items() if value is not None}
        documents[f"{root}/{node}/{name}"] = yaml_text(
            lines, order_keys(name, written, key_orders)
        )
    return documents


def lay_out(request: ModelNodeFrameLayoutRequest) -> ModelNodeFrameComputeResult:
    """The whole operation: join the functions above.

    ``frame = FRAME_COMPUTE.handle(request.frame)``; when ``frame.refusals``, return ``frame`` with
    nothing changed. Otherwise, inside ``try``: ``check_body_digests``; ``complete`` = relative_path -> content of
    ``frame.complete_files``; ``read_frame_types``; ``stem = stem_text(request.frame.node_name)``,
    ``node = "node_<stem>"``, ``root_package = request.frame.package_root``,
    ``root = "src/" + root_package with dots as slashes``, ``top`` = first part of root_package,
    ``handler_class = "Handler" + request.frame.node_name``; then ``check_existing_names``, ``check_places``,
    ``read_owners``, ``read_aliases``, ``check_handler_owner``, ``used = set()``, ``write_types_files``,
    ``check_no_import_cycle``, ``read_handler_signature``, ``write_protocol_files``, ``write_node_files``,
    ``check_existing_used`` (after every Python file is written), ``write_documents``.
    ``except LayoutRefusedError as fault``: return ``ModelNodeFrameComputeResult(refusals=(fault.refusal,))``.

    The result has ``files`` = one ``ModelGeneratedFile(relative_path=path, content=content)`` for every written
    file, sorted by path; ``handler_path`` = "<root>/<handler_path>"; ``request_model``, ``result_model`` and
    ``decisions`` are the frame's; ``models_path``, ``models_module`` and ``complete_files`` stay empty.
    ``adapter_reference`` and ``entry_names`` write nothing.
    """
    frame = FRAME_COMPUTE.handle(request.frame)
    if frame.refusals:
        return frame
    try:
        check_body_digests(request, frame)
        complete = {f.relative_path: f.content for f in frame.complete_files}
        models_source, classes, origins, enums = read_frame_types(frame, complete)
        stem = stem_text(request.frame.node_name)
        node = f"node_{stem}"
        root_package = request.frame.package_root
        root = "src/" + root_package.replace(".", "/")
        top = root_package.split(".")[0]
        handler_class = "Handler" + request.frame.node_name
        existing = check_existing_names(request, classes, enums)
        check_places(request, top, root)
        owner = read_owners(request, classes, existing)
        aliases = read_aliases(request, classes, enums, owner, existing)
        check_handler_owner(request, handler_class, classes, existing)
        used: set[str] = set()
        types_content, edges = write_types_files(
            request,
            models_source,
            classes,
            owner,
            existing,
            origins,
            aliases,
            used,
            top,
        )
        check_no_import_cycle(edges)
        handler_path, handler_source, handler_tree, request_type, result_type = (
            read_handler_signature(complete, node, stem, handler_class)
        )
        protocol_content = write_protocol_files(
            request, request_type, result_type, existing, owner, origins, used, top
        )
        node_content = write_node_files(
            frame,
            complete,
            node,
            root,
            handler_path,
            handler_source,
            handler_tree,
            existing,
            owner,
            origins,
            used,
            top,
        )
        check_existing_used(existing, used)
        locals_of: dict[tuple[str, str], tuple[str, int]] = {}
        for number, local, module, original, _ in import_bindings((request,)):
            conflict = import_alias_conflict(locals_of, module, original, local, number)
            if conflict is not None:
                refuse(ONE_IMPORT_TWO_NAMES, parameter=conflict[0])
        documents = write_documents(
            request,
            root_package,
            root,
            node,
            stem,
            handler_class,
            owner,
            request_type,
            result_type,
        )
        all_files: dict[str, str] = {}
        all_files.update(types_content)
        all_files.update(protocol_content)
        all_files.update(node_content)
        all_files.update(documents)
        return ModelNodeFrameComputeResult(
            files=tuple(
                ModelGeneratedFile(relative_path=path, content=all_files[path])
                for path in sorted(all_files)
            ),
            handler_path=f"{root}/{handler_path}",
            request_model=frame.request_model,
            result_model=frame.result_model,
            decisions=frame.decisions,
        )
    except LayoutRefusedError as fault:
        return ModelNodeFrameComputeResult(refusals=(fault.refusal,))


class HandlerNodeFrameLayout:
    """COMPUTE: put the frame's types, Protocols, exports and documents where the request declares them."""

    handler_type: Literal["node_handler"] = "node_handler"
    handler_category: Literal["compute"] = "compute"

    def handle(
        self, request: ModelNodeFrameLayoutRequest
    ) -> ModelNodeFrameComputeResult:
        """Write the node of ``request.frame`` with every type, Protocol and document at its declared place.

        No file, clock, environment or bus is read or written, no code of the request is imported or run, and the
        same request gives the same bytes. Either every file is returned, or ``files`` is empty and ``refusals``
        holds at least one ModelFrameRefusal with a ``reason`` naming the fault and ``method`` or ``parameter``
        naming the offending record, field, name, path, decision or request field. Never raise for a request the model accepts.

        Calls: HandlerNodeFrameCompute.handle

        FRAME. Call HandlerNodeFrameCompute().handle(request.frame). Its refusals are returned unchanged. The node
        folder is N = "node_<stem>" and the source root R = "src/" + package_root with dots as slashes. The frame's
        ``complete_files`` carry the stored bodies; a request without a body for every decision is refused. Every
        record, enum and request or result class of the frame's models module is a TYPE. The frame's models module
        and models package are never returned.

        DIGESTS. ``body_digests`` names each body of ``frame.bodies`` exactly once and nothing else, and each value
        is the SHA-256 of that body's UTF-8 ``source``.

        OWNERS. Every TYPE has exactly one owner: one place in one ``types_files[].names``, or, for an enum only,
        one entry of ``existing``. No owner, two owners, or a listed name that is not a TYPE is refused. Every
        entry of ``existing`` is an enum of the frame or the ``constant`` of an alias; any other entry, and a name
        twice, is refused. Every alias names a record of a types file and one of its fields, each (record, field)
        once, and its ``constant`` is an entry of ``existing``. ``handler_exports`` is exactly the handler class.
        Each protocol file's ``handler_class`` is the handler class. Protocol names differ from each other and from
        every TYPE and existing name. The handler, the TYPE and Protocol names must be identifiers, and each
        docstring must be non-blank without three double quotes, a backslash or a trailing double quote.

        PLACES. Every ``path`` is a normalized relative POSIX path "src/<top>/.../<name>.py", <top> being the first
        part of package_root, every part before ".py" a Python identifier; no "..", no backslash, no leading "/".
        No path lies under R. No two files share a path. ``existing[].module`` is a dotted module path.

        ORDER AND CYCLES. A types file may not name, in a field, a TYPE of its own file that stands after it. The
        imports between the types files may not form a cycle.

        FILES. ``files`` holds, sorted by path, each with ``relative_path`` from the repository root:
        1. each types file: the two SPDX comment lines of the frame, the declared docstring, an empty line,
           "from __future__ import annotations", an empty line, the imports, two empty lines, then its classes in
           the declared order with two empty lines between, ending in one newline. Each class is the text the frame
           wrote for it, unchanged, except that an aliased field line "x: T" becomes
           "x: T = Field(serialization_alias=CONSTANT)" ("x: T = Field(D, serialization_alias=CONSTANT)" with a
           default D). ``Field`` is then imported from pydantic. An aliased line longer than 88 characters is written
           "x: T = Field(" / the arguments on one line, indented eight blanks / "    )"; if that argument line is
           still longer than 88, one argument per line, each with a trailing comma.
        2. each protocol file: the same head, then
           the imports, two empty lines, "@runtime_checkable" (only when declared), "class <name>(Protocol):", the
           class docstring, an empty line and
           "    def handle(self, request: <Request>) -> <Result>: ..." ; a line longer than 88 characters is written
           "    def handle(" / "        self, request: <Request>" / "    ) -> <Result>: ..."; if the middle line is still longer than 88, "        self," and
           "        request: <Request>," stand on two lines. <Request> and
           <Result> are the annotations of the frame handler's ``handle``. ``typing`` supplies Protocol and, when
           declared, runtime_checkable.
        3. R/N/__init__.py and R/N/handlers/__init__.py exactly as the frame wrote them.
        4. R/N/handlers/handler_<stem>.py: the frame's complete module in which every import of a TYPE or of an
           enum of ``existing`` takes it from its owner. All other imports and every other byte stay.
        5. when ``documents`` is not null, R/N/contract.yaml and R/N/metadata.yaml (below).

        IMPORTS. Each written Python file imports exactly the names it uses and does not define: a TYPE from the
        dotted path of its file (without "src/" and ".py"), an existing name from its declared module, pydantic,
        enum, datetime and typing names where the frame takes them. One ``from`` statement per module. Names are
        ordered as the formatter orders them (constants, classes, others). Statements are grouped standard
        library, other packages, then <top>, groups separated by one empty line, modules in natural order. A
        statement of at most 88 characters is one line; a longer one holds one name per line, each with a trailing
        comma, in parentheses. An ``existing`` name that no written file uses is refused. An import used under
        two local names is refused with the original import in ``parameter``.

        DOCUMENTS. The header is each line of ``documents.header`` as "# <line>" with trailing blanks removed.
        The YAML is ``yaml.dump`` with sort_keys=False, no line wrapping, list items indented under their key.
        contract.yaml, in this key order: name, contract_name, node_name (all N), lifecycle, node_type,
        contract_version, node_version, description, input_model {name, module, description}, output_model
        {name, module, description}, handler {module, class, input_model, output_model}, handler_routing
        {routing_strategy, default_handler "<module>:<class>", handlers [{operation, handler {name, module},
        input_model, output_model}]}, descriptor, runtime_dispatch, event_bus, replay, metadata. Names and modules
        of the models are the handler's input and output TYPE and their owner modules; the handler module is
        package_root.N.handlers.handler_<stem>. metadata.yaml: name (N), version, description,
        omnibase_core_compat, entry_points {"onex.nodes": {N: package_root.N}}, then capabilities, dependencies,
        authors, license, tags, pack, display_name, node_role.

        ``adapter_reference`` and ``entry_names`` write nothing. The result's handler_path, request_model,
        result_model and decisions are the frame's, with handler_path from the repository root; models_path,
        models_module and complete_files stay empty.
        """
        return lay_out(request)


__all__ = ["HandlerNodeFrameLayout"]
