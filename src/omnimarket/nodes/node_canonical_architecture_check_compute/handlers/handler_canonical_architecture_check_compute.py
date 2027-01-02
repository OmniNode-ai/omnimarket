# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Judge changed python files against the rule: logic in node handlers, declarations in contracts (OMN-28642)."""

from __future__ import annotations

import ast
import keyword
import logging
import re
import textwrap
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import PurePosixPath

import yaml

from omnimarket.models.canonical_architecture.model_canonical_architecture_check import (
    ModelArchitectureCommit,
    ModelArchitectureFileChange,
    ModelArchitectureFinding,
    ModelCanonicalArchitectureCheckRequest,
    ModelCanonicalArchitectureCheckResult,
    ModelRepairShareWeek,
    ModelSharedHandlerRevision,
    ModelSharedHandlers,
)

LOG = logging.getLogger(__name__)

Policy = Mapping[str, Sequence[str]]
Origins = Mapping[str, str]
FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef


def has_no_behaviour(node: FunctionNode) -> bool:
    """Return whether the function has no behaviour of its own."""
    body = node.body
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    for stmt in body:
        if isinstance(stmt, ast.Pass):
            continue
        if (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Constant)
            and stmt.value.value is Ellipsis
        ):
            continue
        if isinstance(stmt, ast.Raise) and stmt.exc is not None:
            exc = stmt.exc.func if isinstance(stmt.exc, ast.Call) else stmt.exc
            if isinstance(exc, ast.Name) and exc.id == "NotImplementedError":
                continue
        return False
    return True


def is_forwarding_init(node: FunctionNode) -> bool:
    """Return True when node is a forwarding __init__ calling super().__init__."""
    if node.name != "__init__" or not node.body:
        return False
    body = node.body
    if (
        isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    if len(body) != 1 or not isinstance(body[0], ast.Expr):
        return False
    call = body[0].value
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
        return False
    if call.func.attr != "__init__" or not isinstance(call.func.value, ast.Call):
        return False
    super_call = call.func.value
    return isinstance(super_call.func, ast.Name) and super_call.func.id == "super"


def canonical_place(path: str) -> str:
    """Return the canonical handler path pattern for the given path."""
    parts = PurePosixPath(path).parts
    if len(parts) >= 5 and parts[0] == "src" and parts[2] == "nodes":
        return "/".join(parts[:4]) + "/handlers/handler_<name>.py"
    if len(parts) >= 3 and parts[0] == "src":
        return "src/" + parts[1] + "/nodes/node_<name>/handlers/handler_<name>.py"
    return "nodes/node_<name>/handlers/handler_<name>.py"


def file_language(path: str, text: str) -> str:
    """Return the language of a repository file, or an empty string."""
    name = PurePosixPath(path).name
    if name.endswith((".py", ".pyw")):
        return "python"
    if name.endswith((".sh", ".bash")):
        return "shell"
    if name.endswith((".yaml", ".yml")):
        return "yaml"
    first = text.partition("\n")[0] if text else ""
    if "." not in name and first.startswith("#!"):
        if "python" in first:
            return "python"
        if re.search(r"\b(ba|z|da|k)?sh\b", first):
            return "shell"
    return ""


def file_home(path: str, policy: Policy) -> str:
    """Return the home category for a repository file path."""
    parts = PurePosixPath(path).parts
    if not parts:
        return "outside"
    dirs = parts[:-1]
    name = parts[-1]
    in_node = len(parts) >= 5 and parts[0] == "src" and parts[2] == "nodes"
    if dirs and dirs[0] in policy.get("ignored_dirs", ()):
        return "ignored"
    if (
        in_node
        and len(parts) >= 6
        and parts[4] in policy.get("ignored_dirs", ())
        and name.startswith(tuple(policy.get("ignored_prefixes", ())))
    ):
        return "ignored"
    if any(part in policy.get("data_dirs", ()) for part in dirs) or name.startswith(
        tuple(policy.get("data_prefixes", ()))
    ):
        return "data"
    if in_node:
        if name in policy.get("shell_files", ()):
            return "shell"
        if name == "handler.py" or name.startswith("handler_"):
            return "handler"
        return "helper"
    return "outside"


def import_origins(tree: ast.Module) -> dict[str, str]:
    """Map each imported binding to its origin."""
    origins: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname is not None:
                    origins[alias.asname] = alias.name
                else:
                    origins[alias.name.split(".", 1)[0]] = alias.name.split(".", 1)[0]
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                key = alias.asname if alias.asname is not None else alias.name
                if node.module is None and node.level > 0:
                    origins[key] = "." * node.level + alias.name
                else:
                    origins[key] = (
                        "." * node.level + (node.module or "") + "." + alias.name
                    )
    return origins


def dotted_name(node: ast.expr, origins: Origins) -> str:
    """Return the full dotted name of an expression, resolving imported names."""
    if isinstance(node, ast.Name):
        return origins.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        base = dotted_name(node.value, origins)
        return f"{base}.{node.attr}" if base else ""
    return ""


def touches_outside(node: ast.AST, origins: Origins, policy: Policy) -> bool:
    """Return True when code below node touches something outside the program."""
    inner: set[int] = {
        id(child.value) for child in ast.walk(node) if isinstance(child, ast.Attribute)
    }
    effect_builtins = policy.get("effect_builtins", ())
    effect_methods = policy.get("effect_methods", ())
    effect_names = policy.get("effect_names", ())
    pure_names = policy.get("pure_names", ())
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            if (
                isinstance(child.func, ast.Name)
                and dotted_name(child.func, origins) in effect_builtins
            ):
                return True
            if (
                isinstance(child.func, ast.Attribute)
                and child.func.attr in effect_methods
            ):
                return True
        if isinstance(child, (ast.Name, ast.Attribute)) and id(child) not in inner:
            root: ast.expr = child
            while isinstance(root, ast.Attribute):
                root = root.value
            if not isinstance(root, ast.Name) or root.id not in origins:
                continue
            dotted = dotted_name(child, origins)
            if any(
                dotted == entry or dotted.startswith(entry + ".")
                for entry in effect_names
            ) and not any(
                dotted == entry or dotted.startswith(entry + ".")
                for entry in pure_names
            ):
                return True
    return False


def is_field_rule(
    node: FunctionNode, owner: ast.ClassDef | None, origins: Origins, policy: Policy
) -> bool:
    """Return True when a method only states a limit of the typed fields of its class."""
    if owner is None or touches_outside(node, origins, policy):
        return False
    for decorator in node.decorator_list:
        target: ast.expr = (
            decorator.func if isinstance(decorator, ast.Call) else decorator
        )
        if dotted_name(target, origins) in policy["field_rule_decorators"]:
            return True
    if node.name == "__post_init__":
        is_dataclass = any(
            dotted_name(
                owner_decorator.func
                if isinstance(owner_decorator, ast.Call)
                else owner_decorator,
                origins,
            )
            in policy["dataclass_decorators"]
            for owner_decorator in owner.decorator_list
        )
        if is_dataclass:
            for sub in ast.walk(node):
                if isinstance(sub, ast.Attribute) and isinstance(
                    sub.ctx, (ast.Store, ast.Del)
                ):
                    return False
                if isinstance(sub, ast.Call):
                    if isinstance(sub.func, ast.Name) and sub.func.id == "setattr":
                        return False
                    if (
                        isinstance(sub.func, ast.Attribute)
                        and sub.func.attr == "__setattr__"
                    ):
                        return False
            return True
    return False


def does_module_work(node: ast.stmt, origins: Origins, policy: Policy) -> bool:
    """Return True when a simple statement does work instead of declaring something."""
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return False
    if touches_outside(node, origins, policy):
        return True
    field_calls = policy.get("field_calls", ())
    direct_arg_ids: set[int] = set()
    for child in ast.walk(node):
        if (
            isinstance(child, ast.Call)
            and dotted_name(child.func, origins) in field_calls
        ):
            direct_arg_ids.update(id(arg) for arg in child.args)
            direct_arg_ids.update(id(kw.value) for kw in child.keywords)
    for child in ast.walk(node):
        if isinstance(child, ast.Lambda) and id(child) not in direct_arg_ids:
            return True
    for child in ast.walk(node):
        if isinstance(
            child, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
        ):
            for inner in ast.walk(child):
                if isinstance(inner, ast.Call) and isinstance(
                    inner.func, ast.Attribute
                ):
                    return True
    return False


def is_declarative_branch(node: ast.stmt) -> bool:
    """Return whether a top-level statement only declares something."""
    if isinstance(node, ast.If) and not node.orelse:
        test = node.test
        if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
            return True
        if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
            return True
        if (
            isinstance(test, ast.Compare)
            and isinstance(test.left, ast.Name)
            and test.left.id == "__name__"
            and len(test.ops) == 1
            and isinstance(test.ops[0], ast.Eq)
            and len(test.comparators) == 1
            and isinstance(test.comparators[0], ast.Constant)
            and test.comparators[0].value == "__main__"
            and len(node.body) == 1
            and isinstance(node.body[0], (ast.Expr, ast.Raise))
        ):
            return True
        return False
    if not isinstance(node, ast.Try) or not node.body or not node.handlers:
        return False
    if not all(isinstance(stmt, (ast.Import, ast.ImportFrom)) for stmt in node.body):
        return False
    for handler in node.handlers:
        if not (
            isinstance(handler.type, ast.Name)
            and handler.type.id in {"ImportError", "ModuleNotFoundError"}
        ):
            return False
    parts = [stmt for handler in node.handlers for stmt in handler.body]
    parts.extend(node.orelse)
    parts.extend(node.finalbody)
    for stmt in parts:
        if isinstance(stmt, (ast.Import, ast.ImportFrom, ast.Pass, ast.Raise)):
            continue
        if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Constant):
            continue
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.value, ast.Constant):
            continue
        return False
    return True


def code_size(node: ast.AST) -> int:
    """Count syntax nodes below node, excluding contexts, annotations, and docstrings."""
    total = 0
    stack: list[ast.AST] = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, ast.expr_context):
            continue
        total += 1
        skip_first_body = False
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = current.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                skip_first_body = True
        for field_name, field_value in ast.iter_fields(current):
            if field_name in {"annotation", "returns", "type_params"}:
                continue
            if isinstance(field_value, ast.AST):
                stack.append(field_value)
            elif isinstance(field_value, list):
                items = (
                    field_value[1:]
                    if skip_first_body and field_name == "body"
                    else field_value
                )
                for item in items:
                    if isinstance(item, ast.AST):
                        stack.append(item)
    return total


def logic_statements(
    body: Sequence[ast.stmt],
    origins: Origins,
    policy: Policy,
    owner: ast.ClassDef | None = None,
    prefix: str = "",
) -> list[tuple[str, ast.stmt]]:
    """Return logic statements in source order with names."""
    compound: tuple[type[ast.stmt], ...] = (
        ast.If,
        ast.For,
        ast.AsyncFor,
        ast.While,
        ast.With,
        ast.AsyncWith,
        ast.Try,
        ast.TryStar,
        ast.Match,
    )
    results: list[tuple[str, ast.stmt]] = []
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                not has_no_behaviour(node)
                and not is_forwarding_init(node)
                and not is_field_rule(node, owner, origins, policy)
            ):
                results.append((prefix + node.name, node))
        elif isinstance(node, ast.ClassDef):
            results.extend(
                logic_statements(
                    node.body, origins, policy, node, prefix + node.name + "."
                )
            )
        elif isinstance(node, compound):
            works = any(
                isinstance(inner, ast.stmt)
                and not isinstance(inner, compound)
                and not isinstance(
                    inner, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                )
                and does_module_work(inner, origins, policy)
                for inner in ast.walk(node)
            )
            if not (is_declarative_branch(node) and not works):
                results.append((prefix + type(node).__name__.lower(), node))
        elif does_module_work(node, origins, policy):
            results.append((prefix + "statement", node))
    return results


def embedded_python(text: str) -> list[tuple[int, str]]:
    """Return embedded Python programs with their 1-based start lines."""
    results: list[tuple[int, str]] = []
    heredoc = re.finditer(
        r"""python[\d.]*[^\n]*<<-?[ \t]*(['"]?)(\w+)\1[^\n]*\n(.*?)\n[ \t]*\2[ \t]*(?=\n|$)""",
        text,
        re.S,
    )
    for match in heredoc:
        source = textwrap.dedent(match.group(3))
        source = re.sub(r"\$\{\{.*?\}\}", "X", source, flags=re.S)
        results.append((text.count("\n", 0, match.start()) + 1, source))
    inline = re.finditer(
        r"""python[\d.]*(?:[ \t]+-[A-Za-z]+)*?[ \t]+-c[ \t]+(?:'([^']*)'|"((?:[^"\\]|\\.)*)")""",
        text,
        re.S,
    )
    for match in inline:
        source = (
            match.group(1)
            if match.group(1) is not None
            else match.group(2).replace('\\"', '"')
        )
        source = textwrap.dedent(source)
        source = re.sub(r"\$\{\{.*?\}\}", "X", source, flags=re.S)
        results.append((text.count("\n", 0, match.start()) + 1, source))
    results.sort(key=lambda item: item[0])
    return results


def logic_sizes(path: str, text: str, policy: Policy) -> list[tuple[str, int, int]]:
    """Return (name, line, size) tuples for every piece of logic in a file."""
    language = file_language(path, text)
    if language == "python":
        tree = ast.parse(text)
        return [
            (name, statement.lineno, code_size(statement))
            for name, statement in logic_statements(
                tree.body, import_origins(tree), policy
            )
        ]
    if language == "shell":
        total = 0
        first = 0
        for index, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                if first == 0:
                    first = index
                total += len(re.findall(r"\w+|[^\w\s]", line))
        return [] if total == 0 else [("script", first, total)]
    if language == "yaml":
        results: list[tuple[str, int, int]] = []
        for start, source in embedded_python(text):
            try:
                tree = ast.parse(source)
            except SyntaxError:
                continue
            pieces = [
                (name, statement)
                for name, statement in logic_statements(
                    tree.body, import_origins(tree), policy
                )
                if name != "statement"
            ]
            if pieces:
                results.append(
                    (
                        "python block",
                        start,
                        sum(code_size(statement) for _, statement in pieces),
                    )
                )
        return results
    return []


def contract_handlers(contract_text: str | None) -> list[tuple[str, str]]:
    """Return sorted unique (module, name) pairs named by a contract."""
    if contract_text is None:
        return []
    try:
        parsed: object = yaml.safe_load(contract_text)
    except yaml.YAMLError:
        return []
    found: set[tuple[str, str]] = set()
    stack: list[object] = [parsed]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            modules: list[str] = []
            classes: list[str] = []
            for key, value in item.items():
                if not isinstance(value, str):
                    continue
                if isinstance(key, str) and "module" in key:
                    modules.append(value)
                if (
                    value.isidentifier()
                    and isinstance(key, str)
                    and (key in {"name", "class"} or "handler" in key or "class" in key)
                ):
                    classes.append(value)
            for c in classes:
                for m in modules or [""]:
                    found.add((m, c))
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, str) and item and not any(ch.isspace() for ch in item):
            if ":" in item:
                module, name = item.rsplit(":", 1)
                if module and name.isidentifier():
                    found.add((module, name))
            elif "." in item:
                module, name = item.rsplit(".", 1)
                if module and name.isidentifier():
                    found.add((module, name))
    return sorted(found)


def has_real_handle(
    name: str, module: str, modules: Mapping[str, str], depth: int = 0
) -> bool:
    """Return True when the named class has or inherits a real handle method."""
    if depth > 8:
        return False
    if module in modules:
        key = module
    elif module + ".__init__" in modules:
        key = module + ".__init__"
    else:
        return name.startswith("Handler")
    try:
        tree = ast.parse(modules[key])
    except SyntaxError:
        return False
    origins = import_origins(tree)

    def follow(d: str) -> bool:
        if d.startswith("."):
            n = len(d) - len(d.lstrip("."))
            d = ".".join(key.split(".")[:-n]) + "." + d[n:]
        if "." not in d:
            return False
        mod, cls = d.rsplit(".", 1)
        if not mod:
            return False
        return has_real_handle(cls, mod, modules, depth + 1)

    cls_def: ast.ClassDef | None = None
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == name:
            cls_def = node
            break
    if cls_def is None:
        if name in origins:
            return follow(origins[name])
        return False
    handle: FunctionNode | None = None
    for node in cls_def.body:
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "handle"
        ):
            handle = node
    if handle is not None:
        return not has_no_behaviour(handle)
    top_level = {node.name for node in tree.body if isinstance(node, ast.ClassDef)}
    for base in cls_def.bases:
        target: ast.expr = base.value if isinstance(base, ast.Subscript) else base
        if (
            isinstance(target, ast.Name)
            and target.id in top_level
            and target.id != name
        ):
            if has_real_handle(target.id, module, modules, depth + 1):
                return True
        elif follow(dotted_name(target, origins)):
            return True
    return False


def is_declared_handler(
    path: str, text: str, contract_text: str | None, modules: Mapping[str, str]
) -> bool:
    """Return whether the contract declares this file as a handler."""
    ast.parse(text)
    parts = PurePosixPath(path).parts[1:]
    module = ".".join(parts)[:-3] if parts else ""
    stem = module.rsplit(".", 1)[-1] if module else ""
    package = module.rsplit(".", 1)[0] if "." in module else ""
    known = {**modules, module: text}
    for m, c in contract_handlers(contract_text):
        fits = bool(m) and (m == module or module.endswith("." + m))
        fits = fits or (
            (m == "" or m == package)
            and stem.replace("_", "") == c.lower().replace("_", "")
        )
        if fits and has_real_handle(c, module, known):
            return True
    return False


def shared_module(
    path: str,
    regular: list[str],
    contract_path: str,
) -> str:
    """Return the exact shared module a contract can declare, or an empty string."""
    if path not in regular:
        return ""

    parts = path.split("/")
    if len(parts) != 4:
        return ""
    if parts[0] != "src" or parts[2] != "handlers":
        return ""
    if not parts[3].endswith(".py"):
        return ""

    package = parts[1]
    stem = parts[3][:-3]
    if not stem.startswith("handler_") or len(stem) <= len("handler_"):
        return ""
    if not package.isidentifier() or keyword.iskeyword(package):
        return ""
    if not stem.isidentifier() or keyword.iskeyword(stem):
        return ""

    contract_parts = contract_path.split("/")
    if len(contract_parts) != 5:
        return ""
    if contract_parts[0] != "src" or contract_parts[1] != package:
        return ""
    if contract_parts[2] != "nodes" or contract_parts[4] != "contract.yaml":
        return ""
    if contract_parts[3] in ("", ".", ".."):
        return ""

    return f"{package}.handlers.{stem}"


def plain_contract_problem(
    contract_text: str | None,
) -> str:
    """Identify a non-plain contract before using any declaration in it."""
    if contract_text is None:
        return "unreadable"
    try:
        seen_anchor = False
        document_count = 0
        for event in yaml.parse(contract_text):
            if isinstance(event, yaml.events.AliasEvent):
                return "alias"
            if getattr(event, "anchor", None) is not None:
                seen_anchor = True
            if isinstance(event, yaml.events.DocumentStartEvent):
                document_count += 1
                if document_count > 1:
                    return "multiple documents"
        if document_count != 1:
            return "invalid document count"
        if seen_anchor:
            return "anchor"
        loader = yaml.SafeLoader(contract_text)
        try:
            node = loader.get_single_node()
            if node is None:
                return "empty document"
            if not isinstance(node, yaml.MappingNode):
                return "not a mapping"
            stack: list[yaml.Node] = [node]
            while stack:
                current = stack.pop()
                if isinstance(current, yaml.MappingNode):
                    spellings: set[str] = set()
                    constructed: set[object] = set()
                    for key_node, value_node in current.value:
                        if key_node.tag == "tag:yaml.org,2002:merge":
                            return "merge key"
                        if not isinstance(key_node, yaml.ScalarNode):
                            return "non-scalar key"
                        if key_node.value == "<<":
                            return "merge key"
                        if key_node.value in spellings:
                            return "duplicate key"
                        spellings.add(key_node.value)
                        key_value = loader.construct_object(key_node, deep=False)
                        if key_value == "<<":
                            return "merge key"
                        try:
                            hash(key_value)
                        except Exception:
                            return "non-scalar key"
                        if key_value in constructed:
                            return "duplicate key"
                        constructed.add(key_value)
                        stack.append(value_node)
                elif isinstance(current, yaml.SequenceNode):
                    stack.extend(current.value)
                elif isinstance(current, yaml.ScalarNode):
                    continue
                else:
                    return "invalid node"
            loader.construct_document(node)
        finally:
            loader.dispose()
    except Exception:
        return "invalid yaml"
    return ""


def shared_classes(
    contract_text: str | None,
    shared_module: str,
    plain_contract_problem: str,
) -> list[str]:
    """Read paired class names for this exact module from the two handler positions."""
    if not contract_text or not shared_module or plain_contract_problem:
        return []
    try:
        loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
        document = yaml.load(contract_text, Loader=loader)
    except Exception:
        return []
    if not isinstance(document, dict):
        return []

    def _extract(mapping: object) -> list[str]:
        if not isinstance(mapping, dict):
            return []
        if mapping.get("module") != shared_module:
            return []
        has_class = "class" in mapping
        has_name = "name" in mapping
        if has_class and has_name and mapping["class"] != mapping["name"]:
            return []
        if not has_class and not has_name:
            return []
        value = mapping["class"] if has_class else mapping["name"]
        if not isinstance(value, str) or not value or not value.isidentifier():
            return []
        return [value]

    results: list[str] = []
    if "handler" in document:
        results.extend(_extract(document["handler"]))
    routing = document.get("handler_routing")
    if isinstance(routing, dict):
        handlers = routing.get("handlers")
        if isinstance(handlers, list):
            for entry in handlers:
                if isinstance(entry, dict):
                    results.extend(_extract(entry.get("handler")))
    return results


def owns_shared_handle(
    source: str,
    class_name: str,
) -> bool:
    """Check the final local bindings of the class and its working handle method."""
    try:
        tree: ast.Module = ast.parse(source)
    except SyntaxError:
        return False

    def _writes(node: ast.AST, target: str) -> bool:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return node.name == target
        if isinstance(node, ast.Lambda):
            return False
        if isinstance(node, ast.Name):
            return node.id == target and isinstance(node.ctx, (ast.Store, ast.Del))
        if isinstance(node, ast.Import):
            return any(
                (alias.asname or alias.name.split(".")[0]) == target
                for alias in node.names
            )
        if isinstance(node, ast.ImportFrom):
            return any((alias.asname or alias.name) == target for alias in node.names)
        if isinstance(node, ast.ExceptHandler):
            return node.name == target or any(
                _writes(child, target) for child in ast.iter_child_nodes(node)
            )
        if isinstance(node, ast.MatchAs):
            return node.name == target or any(
                _writes(child, target) for child in ast.iter_child_nodes(node)
            )
        if isinstance(node, ast.MatchStar):
            return node.name == target
        if isinstance(node, ast.MatchMapping):
            return node.rest == target or any(
                _writes(child, target) for child in ast.iter_child_nodes(node)
            )
        if isinstance(node, ast.AnnAssign) and node.value is None:
            return _writes(node.annotation, target)
        if isinstance(node, ast.comprehension):
            return _writes(node.iter, target) or any(
                _writes(cond, target) for cond in node.ifs
            )
        return any(_writes(child, target) for child in ast.iter_child_nodes(node))

    candidate: ast.ClassDef | None = None
    for stmt in tree.body:
        if isinstance(stmt, ast.ClassDef) and stmt.name == class_name:
            candidate = stmt
        elif _writes(stmt, class_name):
            candidate = None
    if candidate is None:
        return False

    valid: bool = False
    for stmt in candidate.body:
        if (
            isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
            and stmt.name == "handle"
        ):
            valid = not has_no_behaviour(stmt)
        elif _writes(stmt, "handle"):
            valid = False
    return valid


def shared_rule(
    original_rule: str,
    source: str,
    shared_classes: list[str],
) -> str:
    """Apply the shared declaration at one revision before measuring misplaced logic."""
    if original_rule == "logic-outside-nodes" and any(
        owns_shared_handle(source, class_name) for class_name in shared_classes
    ):
        return ""
    return original_rule


def shared_declarations(
    path: str, revision: ModelSharedHandlerRevision | None
) -> tuple[list[str], str]:
    """Gather the candidate names and a diagnostic from this revision only."""
    names: list[str] = []
    reason = ""
    if revision is not None and path in revision.regular:
        for location, text in revision.contracts.items():
            module = shared_module(path, revision.regular, location)
            if not module:
                continue
            problem = plain_contract_problem(text)
            if problem in {"anchor", "alias"}:
                reason = f" {location} contains a YAML {problem} and cannot declare a shared handler."
            names.extend(shared_classes(text, module, problem))
    return names, reason


def broken_rule(
    path: str,
    text: str,
    contract_text: str | None,
    policy: Policy,
    modules: Mapping[str, str],
) -> str:
    """Return the architecture rule broken by logic in this file, or empty."""
    home = file_home(path, policy)
    language = file_language(path, text)
    if home == "ignored" or language == "":
        return ""
    if language == "shell":
        return "shell-script"
    if language == "yaml":
        return "embedded-python"
    if home == "shell":
        return "node-shell-logic"
    if home == "data":
        return "logic-in-data-shape"
    if home == "helper":
        return "helper-module"
    if home == "outside":
        return "logic-outside-nodes"
    if home == "handler":
        if is_declared_handler(path, text, contract_text, modules):
            return ""
        for node in ast.parse(text).body:
            if isinstance(node, ast.ClassDef):
                for child in node.body:
                    if (
                        isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and child.name == "handle"
                    ):
                        return "handler-not-in-contract"
        return "helper-module"
    return ""


def names_a_contract(node: ast.AST) -> bool:
    """Return True when code below node names a contract file or calls a contract loader."""
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and isinstance(child.value, str):
            if re.fullmatch(r"(\S*/)?contract\.ya?ml", child.value):
                return True
        elif isinstance(child, ast.Call):
            func = child.func
            callee = func.id if isinstance(func, ast.Name) else ""
            callee = func.attr if isinstance(func, ast.Attribute) else callee
            if re.match(r"_?(load|read)\w*contract", callee):
                return True
    return False


def reads_contract(text: str, lines: Sequence[int]) -> bool:
    """Return True when a statement starting on one of these lines reads a contract."""
    tree = ast.parse(text)
    handles = {
        target.id
        for statement in tree.body
        if isinstance(statement, ast.Assign) and names_a_contract(statement)
        for target in statement.targets
        if isinstance(target, ast.Name)
    }
    return any(
        names_a_contract(node)
        or any(isinstance(n, ast.Name) and n.id in handles for n in ast.walk(node))
        for node in ast.walk(tree)
        if isinstance(node, ast.stmt) and node.lineno in lines
    )


def refusal_text(
    path: str,
    line: int,
    rule: str,
    name: str,
    size: int,
    allowed: int,
    contract_read: bool = False,
) -> str:
    """Return one sentence telling the author what to do."""
    unit = "words and signs" if rule == "shell-script" else "syntax nodes"
    start = f"{path}:{line}: [{rule}] {name} "
    if allowed > 0:
        middle = f"grows this file's logic from {allowed} to {size} {unit} and it may only shrink"
    elif rule == "handler-not-in-contract":
        middle = "is in a handler that the node's contract.yaml does not name by module and class"
    else:
        middle = "is new logic outside a handler"
    if rule == "handler-not-in-contract":
        end = "; name the module and the handler class in the node's contract.yaml"
    else:
        end = f"; write it in a handler class with a handle method that the contract names, in {canonical_place(path)}; another handler that needs it depends on its protocol and gets it from the container, it does not import it"
    if contract_read:
        model = canonical_place(path).replace(
            "handlers/handler_<name>.py", "models/model_<name>.py"
        )
        end += f"; this reads a contract, so do not move the read with it: make the value a field of the handler's typed request, declared in {model} with its value as the default, and use request.<field> in handle; a read in a handler, a helper, a shared loader or a new container registration is refused by one of the architecture, handler injection, file shape or node shape checks"
    elif rule == "logic-outside-nodes" and path.startswith("src/"):
        package = path.split("/")[1]
        end += (
            f". Or use src/{package}/handlers/handler_<name>.py with its own working handle"
            f" and name the full module and class together in a plain src/{package}/nodes/<node>/contract.yaml"
        )
    return start + middle + end


def base_sizes(
    change: ModelArchitectureFileChange,
    policy: Policy,
    modules: Mapping[str, str],
    revision: ModelSharedHandlerRevision | None = None,
) -> dict[str, int]:
    """Return logic sizes already misplaced in the merge base, summed by name."""
    if change.base_text is None:
        return {}
    old = change.old_path or change.path
    try:
        original = broken_rule(
            old, change.base_text, change.base_contract_text, policy, modules
        )
        names, _ = shared_declarations(old, revision)
        if not shared_rule(original, change.base_text, names):
            return {}
        sizes: dict[str, int] = {}
        for name, _line, size in logic_sizes(old, change.base_text, policy):
            sizes[name] = sizes.get(name, 0) + size
        return sizes
    except SyntaxError:
        return {}


def judge_change(
    change: ModelArchitectureFileChange,
    policy: Policy,
    modules: Mapping[str, str],
    inventory: ModelSharedHandlers | None = None,
) -> ModelArchitectureFinding | None:
    """Judge one changed file, returning a finding when its logic is misplaced."""
    if change.head_text is None:
        return None
    try:
        rule = broken_rule(
            change.path, change.head_text, change.contract_text, policy, modules
        )
        names, reason = shared_declarations(
            change.path, inventory.head if inventory else None
        )
        rule = shared_rule(rule, change.head_text, names)
        if rule == "":
            return None
        sizes = logic_sizes(change.path, change.head_text, policy)
    except SyntaxError as exc:
        line = exc.lineno or 1
        return ModelArchitectureFinding.model_validate(
            {
                "path": change.path,
                "line": line,
                "rule": "unreadable-python",
                "name": "module",
                "logic_size": 0,
                "allowed_size": 0,
                "message": f"{change.path}:{line}: [unreadable-python] python cannot parse this file, so where its logic lives cannot be judged",
            }
        )
    if not sizes:
        return None
    allowed = base_sizes(change, policy, modules, inventory.base if inventory else None)
    total = sum(size for _, _, size in sizes)
    allowance = sum(allowed.values())
    if total <= allowance:
        return None
    culprit = next(
        (
            (name, line, size)
            for name, line, size in sizes
            if size > allowed.get(name, 0)
        ),
        sizes[0],
    )
    name, line, _ = culprit
    contract_read = file_language(
        change.path, change.head_text
    ) == "python" and reads_contract(
        change.head_text,
        [line for name, line, size in sizes if size > allowed.get(name, 0)],
    )
    return ModelArchitectureFinding.model_validate(
        {
            "path": change.path,
            "line": line,
            "rule": rule,
            "name": name,
            "logic_size": total,
            "allowed_size": allowance,
            "message": refusal_text(
                change.path, line, rule, name, total, allowance, contract_read
            )
            + reason,
        }
    )


def stays_canonical(paths: Sequence[str], policy: Policy) -> bool | None:
    """Return whether changed product files stay in handlers, contracts and models."""
    product: list[str] = []
    for path in paths:
        parts = PurePosixPath(path).parts
        if parts and parts[0] == "src" and file_home(path, policy) != "ignored":
            product.append(path)

    def _in_node(path: str) -> bool:
        parts = PurePosixPath(path).parts
        return len(parts) >= 5 and parts[2] == "nodes"

    if not any(_in_node(path) for path in product):
        return None
    for path in product:
        if _in_node(path) and not path.endswith(".py"):
            continue
        if path.endswith(".py") and file_home(path, policy) in ("handler", "data"):
            continue
        return False
    return True


def repair_shares(
    commits: Sequence[ModelArchitectureCommit], policy: Policy
) -> list[ModelRepairShareWeek]:
    """Count remaining commits and canonical repairs per week."""
    counts: dict[str, list[int]] = {}
    for commit in commits:
        verdict = stays_canonical(commit.paths, policy)
        if verdict is None:
            continue
        entry = counts.setdefault(commit.week, [0, 0])
        entry[0] += 1
        if verdict:
            entry[1] += 1
    return [
        ModelRepairShareWeek(week=week, node_repairs=total, canonical_repairs=canonical)
        for week, (total, canonical) in sorted(counts.items())
    ]


def was_opened_before_go_live(opened_at: str, policy: Policy) -> bool:
    """Return True when opened before the go-live day."""
    if not opened_at:
        return False
    days = policy.get("go_live_at", [])
    if not days:
        return False
    return datetime.fromisoformat(opened_at) < datetime.fromisoformat(days[0])


class HandlerCanonicalArchitectureCheckCompute:
    """Compute canonical architecture check results for a request."""

    def handle(
        self, request: ModelCanonicalArchitectureCheckRequest
    ) -> ModelCanonicalArchitectureCheckResult:
        policy = request.policy
        findings = sorted(
            (
                finding
                for change in request.changes
                if (
                    finding := judge_change(
                        change, policy, request.modules, request.shared_handlers
                    )
                )
                is not None
            ),
            key=lambda finding: (finding.path, finding.line),
        )
        old = was_opened_before_go_live(request.opened_at, policy)
        for finding in findings:
            if old:
                LOG.warning("opened before go-live, not refused: %s", finding.message)
            else:
                LOG.error("%s", finding.message)
        return ModelCanonicalArchitectureCheckResult(
            status="failed" if findings and not old else "passed",
            files_judged=len(request.changes),
            findings=findings,
            shares=repair_shares(request.commits, policy),
        )


__all__ = ["HandlerCanonicalArchitectureCheckCompute"]
