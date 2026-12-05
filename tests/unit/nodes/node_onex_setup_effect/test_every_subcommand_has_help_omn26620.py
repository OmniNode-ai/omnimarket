# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every customer command and subcommand has a help line (OMN-26620 AC53)."""

from __future__ import annotations

from importlib.metadata import entry_points

import click
import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_onex_setup_effect.cli_plugins import plugins_group

pytestmark = pytest.mark.unit

#: The command groups this package gives a customer.
_CUSTOMER = [
    "cloud",
    "dashboard",
    "delegation",
    "local",
    "login",
    "logout",
    "metering",
    "models",
    "plugins",
    "secret",
    "settings",
    "setup",
    "stack",
    "tenant",
    "tui",
    "update",
]


def _without_help(command: click.Command, path: str) -> list[str]:
    missing = [] if command.get_short_help_str().strip() else [path]
    if isinstance(command, click.Group):
        context = click.Context(command)
        for name in command.list_commands(context):
            sub = command.get_command(context, name)
            if sub is not None and not sub.hidden:
                missing += _without_help(sub, f"{path} {name}")
    return missing


def test_every_subcommand_has_help() -> None:
    commands = {entry.name: entry for entry in entry_points(group="onex.cli")}
    missing = [
        path
        for name in _CUSTOMER
        for path in _without_help(commands[name].load(), name)
    ]
    assert missing == []


def test_plugins_help_describes_each_command() -> None:
    output = CliRunner().invoke(plugins_group, ["--help"]).output
    lines = output.split("Commands:\n", 1)[1].splitlines()
    described = {line.split()[0]: line.split()[1:] for line in lines if line.strip()}
    for name in ("disable", "enable", "info", "list"):
        assert len(described[name]) > 2, output
