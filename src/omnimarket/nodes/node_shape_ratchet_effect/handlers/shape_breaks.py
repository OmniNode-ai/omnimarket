# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Find the shape breaks of one checkout's node packages (OMN-27106).

Outside work is judged by omnibase_core: ``check_no_io_outside_effects`` for every non-effect node, plus
``ValidatorNodePurity`` on compute and reducer nodes for the lines only it sees. A module is judged against the
nearest node contract above it, and a handler module a contract binds from outside its node package is judged
against that contract. Three rules are read from the contract alone: a reducer declares no outgoing command topic,
an orchestrator declares no ``state_io``, and a node of any kind with a subscribed and a published topic declares a
golden case and an error case in ``chain_scenarios`` (OMN-28341). A ``refusals`` entry is neither case, and a block
that does not parse declares none.

An entry's text is the name the check reports (``datetime.now(...)``, ``import of httpx``), never the source line:
editing a listed line does not break its entry, and a second use of the same name in the file is a new entry.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator, Mapping
from pathlib import Path

import yaml
from omnibase_core.enums.enum_chain_scenario_kind import EnumChainScenarioKind
from omnibase_core.models.contracts.subcontracts.model_chain_scenario_subcontract import (
    ModelChainScenarioSubcontract,
)
from omnibase_core.models.contracts.subcontracts.model_validator_rule import (
    ModelValidatorRule,
)
from omnibase_core.models.finding_baseline.model_source_finding import (
    ModelSourceFinding,
)
from omnibase_core.models.nodes.no_utcnow_check.model_source_file import (
    ModelSourceFile,
)
from omnibase_core.models.validation.model_no_io_outside_effects_facts import (
    ModelNoIoOutsideEffectsFacts,
)
from omnibase_core.validation.checker_no_io_outside_effects import (
    RULE_SCOPE,
    check_no_io_outside_effects,
    resolve_declared_archetype,
)
from omnibase_core.validation.validator_no_io_outside_effects import (
    ValidatorNoIoOutsideEffects,
)
from omnibase_core.validation.validator_node_purity import ValidatorNodePurity
from pydantic import ValidationError

from omnimarket.nodes.node_shape_ratchet_effect.models import (
    EnumShapeRule,
    ModelShapeRatchetPolicy,
)

_CONTRACT = "contract.yaml"
_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_KINDS = frozenset({"compute", "effect", "reducer", "orchestrator"})
_ISSUE_MARK = " in a non-EFFECT node package"
_CALL = "(...)"
_IMPORT = "import of "
_ENV_NAMES = frozenset({"environ", "getenv"})
_HANDED_IN_ENV = ("environ.", "environ[")


def _is_judged(path: Path) -> bool:
    parts = path.parts
    return (
        "tests" not in parts
        and "__pycache__" not in parts
        and not path.name.startswith("test_")
        and path.name != "conftest.py"
    )


def _outgoing_topics(contract: Mapping[str, object]) -> Iterator[str]:
    """Every topic the contract declares the node sends."""
    bus = contract.get("event_bus")
    dispatch = contract.get("runtime_dispatch")
    declared: list[object] = [
        contract.get("publish_topics"),
        contract.get("published_events"),
        contract.get("terminal_event"),
        contract.get("terminal_events"),
    ]
    if isinstance(bus, dict):
        declared.append(bus.get("publish_topics"))
    if isinstance(dispatch, dict):
        declared.append(dispatch.get("terminal_events"))
    yield from _topic_names(declared)


def _incoming_topics(contract: Mapping[str, object]) -> Iterator[str]:
    """Every topic the contract declares the node subscribes to."""
    bus = contract.get("event_bus")
    declared: list[object] = [contract.get("subscribe_topics")]
    if isinstance(bus, dict):
        declared.append(bus.get("subscribe_topics"))
    yield from _topic_names(declared)


def _topic_names(declared: list[object]) -> Iterator[str]:
    """The topic strings inside the declared values, whichever way they are nested."""
    while declared:
        value = declared.pop(0)
        if isinstance(value, str):
            yield value
        elif isinstance(value, list | tuple):
            declared.extend(value)
        elif isinstance(value, dict):
            declared.extend([value["topic"]] if "topic" in value else value.values())


def _declares_both_cases(contract: Mapping[str, object]) -> bool:
    """True when ``chain_scenarios`` parses and holds a golden case and an error case."""
    try:
        scenario = ModelChainScenarioSubcontract.model_validate(
            contract.get("chain_scenarios")
        )
    except ValidationError:
        return False
    return {case.kind for case in scenario.cases} >= set(EnumChainScenarioKind)


def _is_command_topic(topic: str) -> bool:
    return topic.split(".")[:2] == ["onex", "cmd"]


def _bound_modules(contract: Mapping[str, object]) -> Iterator[str]:
    """The handler modules the contract binds."""
    handler = contract.get("handler")
    if isinstance(handler, dict):
        yield str(handler.get("module") or "")
    routing = contract.get("handler_routing")
    if not isinstance(routing, dict):
        return
    default = routing.get("default_handler")
    if isinstance(default, str):
        yield default.split(":", 1)[0]
    for entry in routing.get("handlers") or ():
        if not isinstance(entry, dict):
            continue
        yield str(entry.get("handler_module") or "")
        nested = entry.get("handler")
        if isinstance(nested, dict):
            yield str(nested.get("module") or "")


def _module_file(source_root: Path, module: str) -> Path | None:
    base = source_root.joinpath(*module.split("."))
    for candidate in (base.with_suffix(".py"), base / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def _uses_only(tree: ast.Module, module: str, names: frozenset[str]) -> bool:
    """True when the module takes nothing from ``module`` but the given names."""
    aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            aliases.update(a.asname or a.name for a in node.names if a.name == module)
        elif (
            isinstance(node, ast.ImportFrom)
            and node.module == module
            and any(a.name not in names for a in node.names)
        ):
            return False
    qualified: set[int] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in aliases
        ):
            if node.attr not in names:
                return False
            qualified.add(id(node.value))
    return not any(
        isinstance(node, ast.Name) and node.id in aliases and id(node) not in qualified
        for node in ast.walk(tree)
    )


def _takes_process_environment(tree: ast.Module) -> bool:
    """True when the module takes the process environment from ``os`` itself, by attribute or by import."""
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.ImportFrom)
            and node.module == "os"
            and any(alias.name in _ENV_NAMES for alias in node.names)
        ):
            return True
        if (
            isinstance(node, ast.Attribute)
            and node.attr in _ENV_NAMES
            and isinstance(node.value, ast.Name)
            and node.value.id == "os"
        ):
            return True
    return False


def _is_false_hit(
    detail: str, tree: ast.Module, policy: ModelShapeRatchetPolicy
) -> bool:
    """A reported name that does no outside work: a type, or a read of a mapping the caller handed in."""
    if detail.startswith(_HANDED_IN_ENV):
        return not _takes_process_environment(tree)
    if detail.endswith(_CALL):
        return detail.removesuffix(_CALL).rsplit(".", 1)[-1] in policy.type_only_callees
    if not detail.startswith(_IMPORT):
        return False
    module = detail.removeprefix(_IMPORT)
    if module in policy.type_only_imports:
        return True
    names = policy.type_only_names.get(module)
    return names is not None and _uses_only(tree, module, frozenset(names))


class ShapeBreaks:
    """The findings of one checkout, by rule. ``errors`` are inputs nothing could judge."""

    def __init__(self, root: Path, policy: ModelShapeRatchetPolicy) -> None:
        self._root = root
        self._policy = policy
        self._rules: Mapping[str, ModelValidatorRule] = {
            rule.rule_id: rule for rule in ValidatorNoIoOutsideEffects().contract.rules
        }
        self._purity = ValidatorNodePurity()
        self.found: dict[EnumShapeRule, list[ModelSourceFinding]] = {
            rule: [] for rule in EnumShapeRule
        }
        self.errors: list[str] = []
        self.files_read = 0

    def _label(self, path: Path) -> str:
        return path.relative_to(self._root).as_posix()

    def _add(
        self, rule: EnumShapeRule, path: str, line: int, code: str, text: str
    ) -> None:
        self.found[rule].append(
            ModelSourceFinding(
                path=path,
                line=line,
                rule=code,
                text=text,
                message=f"{rule.value}: {code}: {text}",
            )
        )

    def scan(self) -> ShapeBreaks:
        nodes = self._root / self._policy.nodes_dir
        if not nodes.is_dir():
            self.errors.append(f"{self._policy.nodes_dir}: no such directory")
            return self
        owners = {path.parent: path for path in sorted(nodes.rglob(_CONTRACT))}
        modules: dict[Path, list[Path]] = {directory: [] for directory in owners}
        orphans: set[Path] = set()
        for module in sorted(nodes.rglob("*.py")):
            if not _is_judged(module.relative_to(nodes)):
                continue
            owner = next((p for p in module.parents if p in owners), None)
            if owner is not None:
                modules[owner].append(module)
            elif module.parent != nodes:
                orphans.add(nodes / module.relative_to(nodes).parts[0])
        for directory in sorted(orphans):
            self._add(
                EnumShapeRule.NODE_KIND_UNREADABLE,
                self._label(directory),
                0,
                RULE_SCOPE,
                f"no {_CONTRACT}",
            )
        for directory, contract_path in owners.items():
            self._node(directory, contract_path, modules[directory])
        return self

    def _node(self, directory: Path, contract_path: Path, modules: list[Path]) -> None:
        label = self._label(contract_path)
        raw = contract_path.read_text(encoding="utf-8")
        try:
            data = yaml.load(raw, Loader=_LOADER)
        except yaml.YAMLError as exc:
            self.errors.append(f"{label}: contract does not parse: {exc}")
            return
        if not isinstance(data, dict):
            self.errors.append(f"{label}: contract is not a mapping")
            return
        if (
            any(_incoming_topics(data))
            and any(_outgoing_topics(data))
            and not _declares_both_cases(data)
        ):
            self._add(
                EnumShapeRule.SCENARIO_DEBT,
                label,
                0,
                "scenario_debt",
                "declares no golden case or no error case",
            )
        descriptor = data.get("descriptor")
        archetype = (
            descriptor.get("node_archetype") if isinstance(descriptor, dict) else None
        )
        kind = resolve_declared_archetype(
            [data.get("node_type"), archetype], set(_KINDS)
        )
        if kind is None:
            self._add(
                EnumShapeRule.NODE_KIND_UNREADABLE,
                label,
                0,
                RULE_SCOPE,
                f"node_type={data.get('node_type')} node_archetype={archetype}",
            )
            return
        if kind == "effect":
            return
        if kind == "reducer":
            for topic in sorted(set(_outgoing_topics(data))):
                if _is_command_topic(topic):
                    self._add(
                        EnumShapeRule.REDUCER_SENDS_COMMAND,
                        label,
                        0,
                        "reducer_publishes_command",
                        topic,
                    )
        if kind == "orchestrator" and data.get("state_io"):
            self._add(
                EnumShapeRule.ORCHESTRATOR_STATE_IO,
                label,
                0,
                "orchestrator_state_io",
                "state_io",
            )
        source_root = self._root / Path(self._policy.nodes_dir).parts[0]
        outside = {
            path
            for name in _bound_modules(data)
            if name.startswith("omnimarket.")
            and (path := _module_file(source_root, name)) is not None
            and not path.is_relative_to(directory)
            and not path.is_relative_to(self._root / self._policy.nodes_dir)
        }
        # The checker parses the contract it is handed once per module, and takes only the kind from it, so it is
        # handed the kind already resolved above rather than the whole file (two thirds of the run otherwise).
        contract = ModelSourceFile(path=label, source=f"node_type: {kind}\n")
        for module in (*modules, *sorted(outside)):
            self._module(kind, contract, module)

    def _module(self, kind: str, contract: ModelSourceFile, module: Path) -> None:
        label = self._label(module)
        source = module.read_text(encoding="utf-8")
        self.files_read += 1
        try:
            tree = ast.parse(source, filename=label)
        except SyntaxError as exc:
            self.errors.append(f"{label}: module does not parse: {exc}")
            return
        orchestrator = kind == "orchestrator"
        rule = (
            EnumShapeRule.ORCHESTRATOR_OUTSIDE_WORK
            if orchestrator
            else EnumShapeRule.COMPUTE_REDUCER_OUTSIDE_WORK
        )
        seen_lines: set[int] = set()
        issues = check_no_io_outside_effects(
            ModelNoIoOutsideEffectsFacts(
                contract=contract, module=ModelSourceFile(path=label, source=source)
            ),
            self._rules,
        )
        for issue in issues:
            prefix = f"{issue.file_path}:{issue.line_number}: "
            if not issue.message.startswith(prefix) or _ISSUE_MARK not in issue.message:
                self.errors.append(f"{label}: unreadable finding: {issue.message}")
                continue
            line = issue.line_number or 0
            seen_lines.add(line)
            code = str(issue.rule_name)
            if orchestrator and code in self._policy.orchestrator_excluded_rules:
                continue
            detail = issue.message.removeprefix(prefix).split(_ISSUE_MARK, 1)[0]
            if not _is_false_hit(detail, tree, self._policy):
                self._add(rule, label, line, code, detail)
        if orchestrator:
            return
        for violation in self._purity.check_source(Path(label), source):
            if violation.line in seen_lines:
                continue
            code = f"node_purity_{violation.rule.value}"
            self._add(rule, label, violation.line, code, violation.message)


__all__ = ["ShapeBreaks"]
