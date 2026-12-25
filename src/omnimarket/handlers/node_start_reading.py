# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read what a node contract declares about who starts it, and whether the declared thing holds (OMN-28363).

The one reader of a declared start: the push-time trigger check and the commit-time contract-surface check both call
it. A declaration is never taken on its word. The thing it names is read through ``read``, which serves a
repository-relative path from the snapshot the caller judges and returns None when there is no readable file.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import yaml
from omnibase_infra.topics.platform_topic_suffixes import SUFFIX_RUNTIME_TICK
from pydantic import ValidationError

from omnimarket.models.model_node_trigger import (
    INSTALLER_REGISTRY_NODE,
    NODE_PACKAGE_PREFIX,
    ModelNodeStartReading,
    ModelRuntimeDispatchTriggers,
)
from omnimarket.models.model_smoke_request import (
    SmokeRequestError,
    parse_contract_smoke_request,
)

# The source directory of the node packages, from the one declaration of their package name.
NODES_DIR = "/".join(("src", *NODE_PACKAGE_PREFIX.rstrip(".").split(".")))
CONTRACT_FILE = "contract.yaml"
_TESTS_DIR = "tests"

ReadRepoFile = Callable[[str], str | None]


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def has_schedule(contract: Mapping[str, Any]) -> bool:
    if contract.get("schedule"):
        return True
    return any(
        isinstance(block, dict) and block.get("schedule")
        for block in _mapping(contract.get("config")).values()
    )


def subscribes_to_tick(subscribe: object) -> bool:
    topics = subscribe if isinstance(subscribe, list) else []
    # The event name of the platform's tick topic, so every producer's runtime tick counts.
    tick_event = SUFFIX_RUNTIME_TICK.split(".")[-2]
    return any(tick_event in str(topic) for topic in topics)


def installer_units(read: ReadRepoFile) -> Mapping[str, Mapping[str, Any]]:
    """The ``units`` table of the host installer registry; empty when it does not read."""
    text = read(f"{NODES_DIR}/{INSTALLER_REGISTRY_NODE}/{CONTRACT_FILE}")
    try:
        loaded = yaml.safe_load(text or "")
    except yaml.YAMLError:
        return {}
    units = _mapping(loaded).get("units")
    return units if isinstance(units, dict) else {}


def _names(command: str, node: str) -> bool:
    """True when the command holds the node's name as a whole word, not as part of a longer name."""
    return re.search(rf"(?<!\w){re.escape(node)}(?!\w)", command) is not None


def _caller_problem(read: ReadRepoFile, node: str, path: str) -> str | None:
    """Why this caller path runs nothing, or None when it is a real caller."""
    relative = Path(path)
    own_dir = Path(NODES_DIR) / node
    if relative.is_absolute() or ".." in relative.parts:
        return f"{path}: not a path inside the repository"
    if relative.parts[:1] == (_TESTS_DIR,):
        return f"{path}: a test runs nothing"
    if own_dir in (relative, *relative.parents):
        return f"{path}: the node's own directory is not its caller"
    text = read(relative.as_posix())
    if text is None:
        return f"{path}: no such readable file"
    if node not in text:
        return f"{path}: does not name {node}"
    return None


def read_node_start(
    node: str,
    contract: Mapping[str, Any],
    units: Mapping[str, Mapping[str, Any]],
    read: ReadRepoFile,
) -> ModelNodeStartReading:
    """Judge every start the contract declares; the caller decides what each answer means for it."""
    holds: list[str] = []
    subscribe = _mapping(contract.get("event_bus")).get("subscribe_topics")
    if has_schedule(contract) and (
        subscribes_to_tick(subscribe) or contract.get("schedule")
    ):
        holds.append("schedule")
    try:
        triggers = ModelRuntimeDispatchTriggers.model_validate(
            _mapping(contract.get("runtime_dispatch"))
        )
    except ValidationError as exc:
        fields = ", ".join(
            ".".join(str(part) for part in err["loc"]) for err in exc.errors()
        )
        return ModelNodeStartReading(holds=tuple(holds), invalid_fields=fields)
    problems: list[str] = []
    try:
        if parse_contract_smoke_request(contract) is not None:
            holds.append("smoke_request")
    except SmokeRequestError as exc:
        problems.append(f"{exc} ({', '.join(exc.fields)})")
    unnamed_command = None
    if triggers.on_demand is not None:
        if _names(triggers.on_demand.command, node):
            holds.append("on_demand")
        else:
            unnamed_command = triggers.on_demand.command
    if triggers.host_unit is not None:
        if triggers.host_unit.runs_node(units, node):
            holds.append("host_unit")
        else:
            problems.append(
                f"host unit {triggers.host_unit.unit} does not exist, has no schedule or runs no module of {node}"
            )
    if triggers.callers:
        caller_problems = [
            problem
            for caller in triggers.callers
            if (problem := _caller_problem(read, node, caller.path)) is not None
        ]
        if caller_problems:
            problems.extend(caller_problems)
        else:
            holds.append("callers")
    return ModelNodeStartReading(
        holds=tuple(holds),
        problems=tuple(problems),
        unnamed_command=unnamed_command,
    )


__all__: list[str] = [
    "CONTRACT_FILE",
    "NODES_DIR",
    "ReadRepoFile",
    "has_schedule",
    "installer_units",
    "read_node_start",
    "subscribes_to_tick",
]
