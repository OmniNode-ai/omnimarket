# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``handle(ModelTriggerCheckRequest) -> ModelTriggerCheckResult``: does anything run each node?

A node needs a trigger when its contract sets ``runtime_dispatch.external_trigger``, subscribes to no topic, or
subscribes to command topics only with no runtime tick and no schedule: the event bus never starts it, or starts it
only when something publishes its command. Such a node declares what does, in one of:

* a subscription to the platform runtime tick together with a ``schedule`` (top level or under ``config``);
* a top-level ``schedule`` block;
* ``runtime_dispatch.host_unit``: a unit of the host installer registry that has a schedule and runs a module of the node;
* a top-level ``smoke_request`` cell that validates (its principal is a ``settings:`` reference);
* ``runtime_dispatch.on_demand``: the command that runs it and the owner who answers for it;
* ``runtime_dispatch.callers``: files of the repository that exist and name the node (the node's own directory and
  the tests are no caller).

A declaration that names something that does not hold is refused as a bad declaration, never passed.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from omnimarket.handlers.node_start_reading import (
    CONTRACT_FILE,
    NODES_DIR,
    ReadRepoFile,
    has_schedule,
    installer_units,
    read_node_start,
    subscribes_to_tick,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.models import (
    EnumTriggerFindingReason,
    ModelTriggerCheckRequest,
    ModelTriggerCheckResult,
    ModelTriggerFinding,
)


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _command_topics_only(subscribe: object) -> bool:
    topics = subscribe if isinstance(subscribe, list) else []
    return bool(topics) and all(".cmd." in str(topic) for topic in topics)


def _externally_produced(contract: Mapping[str, Any], subscribe: object) -> bool:
    """True when every subscribed topic is declared under ``externally_produced_topics``: a producer outside the node starts it."""
    topics = subscribe if isinstance(subscribe, list) else []
    produced = contract.get("externally_produced_topics")
    declared = {
        str(entry.get("topic") if isinstance(entry, Mapping) else entry)
        for entry in (produced if isinstance(produced, list) else [])
    }
    return bool(topics) and all(str(topic) in declared for topic in topics)


def _reader(root: Path) -> ReadRepoFile:
    """Serve a repository-relative path from the working tree under ``root``."""

    def read(path: str) -> str | None:
        try:
            return (root / path).read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return None

    return read


class HandlerTriggerDeclarationCheck:
    def handle(self, request: ModelTriggerCheckRequest) -> ModelTriggerCheckResult:
        root = Path(request.root)
        contracts = (
            self._all_contracts(root) if request.all_nodes else request.contracts
        )
        read = _reader(root)
        units = installer_units(read)
        findings: list[ModelTriggerFinding] = []
        needing = 0
        for contract_path in contracts:
            node = Path(contract_path).parent.name
            try:
                loaded = yaml.safe_load((root / contract_path).read_text("utf-8"))
            except (OSError, UnicodeError, yaml.YAMLError) as exc:
                loaded, why = None, f"unreadable: {type(exc).__name__}"
            else:
                why = "not a mapping"
            if not isinstance(loaded, dict):
                findings.append(
                    self._finding(
                        node,
                        contract_path,
                        EnumTriggerFindingReason.UNREADABLE_CONTRACT,
                        why,
                    )
                )
                continue
            if not self._needs_trigger(loaded):
                continue
            needing += 1
            finding = self._judge(read, node, contract_path, loaded, units)
            if finding is not None:
                findings.append(finding)
        return ModelTriggerCheckResult(
            checked=len(contracts), needing_trigger=needing, findings=tuple(findings)
        )

    @staticmethod
    def _finding(
        node: str, contract: str, reason: EnumTriggerFindingReason, detail: str
    ) -> ModelTriggerFinding:
        return ModelTriggerFinding(
            node=node, contract=contract, reason=reason, detail=detail
        )

    @staticmethod
    def _all_contracts(root: Path) -> tuple[str, ...]:
        return tuple(
            sorted(
                path.relative_to(root).as_posix()
                for path in (root / NODES_DIR).glob(f"*/{CONTRACT_FILE}")
            )
        )

    @staticmethod
    def _needs_trigger(contract: Mapping[str, Any]) -> bool:
        dispatch = _mapping(contract.get("runtime_dispatch"))
        subscribe = _mapping(contract.get("event_bus")).get("subscribe_topics")
        return (
            bool(dispatch.get("external_trigger"))
            or not subscribe
            or (
                _command_topics_only(subscribe)
                and not subscribes_to_tick(subscribe)
                and not has_schedule(contract)
                and not _externally_produced(contract, subscribe)
            )
        )

    def _judge(
        self,
        read: ReadRepoFile,
        node: str,
        contract_path: str,
        contract: Mapping[str, Any],
        units: Mapping[str, Mapping[str, Any]],
    ) -> ModelTriggerFinding | None:
        start = read_node_start(node, contract, units, read)
        # An on_demand command is accepted here whether or not it names the node; the
        # contract-surface check asks for the name.
        if start.holds or (
            not start.invalid_fields and start.unnamed_command is not None
        ):
            return None
        if start.invalid_fields:
            return self._finding(
                node,
                contract_path,
                EnumTriggerFindingReason.INVALID_DECLARATION,
                f"runtime_dispatch declares a trigger with an invalid field: {start.invalid_fields}",
            )
        if start.problems:
            return self._finding(
                node,
                contract_path,
                EnumTriggerFindingReason.INVALID_DECLARATION,
                "; ".join(start.problems),
            )
        return self._finding(
            node,
            contract_path,
            EnumTriggerFindingReason.NO_TRIGGER_DECLARED,
            "no runtime-tick subscription with a schedule, schedule block, smoke_request, host_unit, on_demand or callers",
        )
