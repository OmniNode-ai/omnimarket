# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every onex command and subcommand has a help line (OMN-26620 AC53)."""

from __future__ import annotations

from importlib.metadata import entry_points

import click
import pytest
from click.testing import CliRunner
from omnibase_core.cli.cli_commands import cli

from omnimarket.nodes.node_onex_setup_effect.cli_plugins import plugins_group

pytestmark = pytest.mark.unit


def _walk(command: click.Command, path: str) -> dict[str, click.Command]:
    """``command`` and everything under it, hidden commands included."""
    found = {path: command}
    if isinstance(command, click.Group):
        context = click.Context(command)
        for name in command.list_commands(context):
            sub = command.get_command(context, name)
            assert sub is not None, f"{path} {name} is listed but does not load"
            found |= _walk(sub, f"{path} {name}")
    return found


def test_every_subcommand_has_help(monkeypatch: pytest.MonkeyPatch) -> None:
    # Without the operator switch the root lists only the customer groups.
    monkeypatch.setenv("ONEX_CLI_SHOW_ALL_COMMANDS", "1")

    found = _walk(cli, "onex")

    # The walk reached everything installed packages and the root itself register.
    registered = {entry.name for entry in entry_points(group="onex.cli")}
    registered |= set(cli.commands)
    registered |= {"config", "doctor", "init", "install"}
    assert {f"onex {name}" for name in registered} <= set(found)

    missing = [
        path
        for path, command in found.items()
        if not command.get_short_help_str().strip()
    ]
    assert missing == []


def test_plugins_help_describes_each_command() -> None:
    output = CliRunner().invoke(plugins_group, ["--help"]).output
    lines = output.split("Commands:\n", 1)[1].splitlines()
    described = {line.split()[0]: line.split()[1:] for line in lines if line.strip()}
    for name in ("disable", "enable", "info", "list"):
        assert len(described[name]) > 2, output
