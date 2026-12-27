# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Join external dispatch registrations to a contract from the same source tree."""

from __future__ import annotations

import tomllib
from collections.abc import Callable, Mapping

import yaml

from omnimarket.handlers.adapter_skill_command_source import local_skill_nodes
from omnimarket.handlers.ticket_command_source import ticket_cli_sends
from omnimarket.models.scm import ModelScmTopics

_MISSING = (OSError, KeyError, TypeError, ValueError, SyntaxError, yaml.YAMLError)


def _sole_command(source: str, node: str, skills: set[str]) -> str | None:
    contract = yaml.safe_load(source)
    if contract["name"] != node:
        return None
    topic = contract["runtime_dispatch"]["command_topic"]
    # RuntimeLocal uses the first raw subscription, before filtering for commands.
    if isinstance(topic, str) and contract["event_bus"]["subscribe_topics"] == [topic]:
        if node not in skills:
            ModelScmTopics(
                command=topic, **contract["runtime_dispatch"]["terminal_events"]
            )
        return topic
    return None


def _skill_callers(project: str, read: Callable[[str], str]) -> set[str]:
    try:
        return local_skill_nodes(project, read("uv.lock"))
    except _MISSING:
        return set()


def _cli_caller(module: str, entry: str | None, read: Callable[[str], str]) -> bool:
    if entry != "omnimarket.handlers.ticket.ticket_cli:ticket_group":
        return False
    return ticket_cli_sends(
        module,
        read("src/omnimarket/handlers/ticket/ticket_cli.py"),
        read("src/omnimarket/handlers/scm/handler_scm_dispatch.py"),
    )


def registered_commands(
    missing: Mapping[str, set[str]], read: Callable[[str], str]
) -> dict[str, str]:
    """Count only the addressed consumer. A declaration alone never earns credit."""
    try:
        project = read("pyproject.toml")
        entries = tomllib.loads(project)["project"]["entry-points"]
        nodes = entries["onex.nodes"]
        registrations = entries.get("onex.cli", {})
        cli = registrations.get("ticket") if isinstance(registrations, dict) else None
    except _MISSING:
        return {}
    if not isinstance(nodes, dict):
        return {}
    result = {}
    skills = _skill_callers(project, read)
    for node, topics in missing.items():
        module = f"omnimarket.nodes.{node}"
        if nodes.get(node) != module or not node.isidentifier():
            continue
        try:
            command = _sole_command(
                read(f"src/omnimarket/nodes/{node}/contract.yaml"), node, skills
            )
            if command is None or command not in topics:
                continue
            if node in skills or _cli_caller(module, cli, read):
                result[node] = command
        except _MISSING:
            continue
    return result
