"""OMN-27629 (onex 0.0.7): every onex command omnimarket owns prints its --help as plain text.

click prints a docstring as written, so reST markup such as ``local`` showed its backticks in
`onex models add --help` and eight other commands a customer's onex has. Commands that omnibase_core or
omnibase_infra own are fixed in those repos, so only omnimarket's are checked here.
"""

from __future__ import annotations

import inspect

import click
from omnibase_core.cli.cli_commands import cli


def _owner(command: click.Command) -> str:
    return inspect.unwrap(command.callback).__module__ if command.callback else ""


def _helps(command: click.Command, path: tuple[str, ...]) -> list[tuple[str, str, str]]:
    ctx = click.Context(command, info_name=" ".join(path))
    found = [(" ".join(path), command.get_help(ctx), _owner(command))]
    if isinstance(command, click.Group):
        for name in command.list_commands(ctx):
            sub = command.get_command(ctx, name)
            if sub is not None and not sub.hidden:
                found += _helps(sub, (*path, name))
    return found


def test_onex_help_has_no_raw_backticks() -> None:
    helps = _helps(cli, ("onex",))
    assert any(path == "onex models add" for path, _, _ in helps)
    marked = [
        f"{path} ({owner})"
        for path, text, owner in helps
        if "``" in text and owner.startswith("omnimarket")
    ]
    assert marked == [], "\n".join(marked)
