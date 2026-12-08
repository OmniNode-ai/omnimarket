# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The customer ``onex`` launcher: sign in first, then every command (OMN-25070 amendment 8).

``omninode-onex`` points ``onex`` here. The launcher checks the stored sign-in once,
before any command runs, and then hands over to omnibase_core's cli. Signed out, every
command refuses with one sentence and a non-zero exit, except the commands a person
needs to get signed in, get out, or fix their install; those are matched by their full
command path, so allowing ``plugins uninstall`` does not allow the rest of ``plugins``.

The check fails closed: it does not look at the package version, and a stored sign-in
that cannot be read or renewed refuses with the same sentence, never a traceback.
``python -m omnibase_core.cli.cli_commands`` does not pass through here and stays as it was.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from typing import Final

import click

__all__ = ["ALLOWED_SIGNED_OUT", "SIGN_IN_FIRST", "command_path", "hand_over", "main"]

SIGN_IN_FIRST: Final = "Sign in first: run onex login."

#: Full command paths that run with nobody signed in. The empty path is bare ``onex``,
#: which opens the TUI and its own sign-in screen; ``tui`` is the same entry.
ALLOWED_SIGNED_OUT: Final[frozenset[tuple[str, ...]]] = frozenset(
    {
        (),
        ("tui",),
        ("login",),
        ("logout",),
        ("update",),
        ("uninstall",),
        ("plugins", "uninstall"),
        ("plugins", "disable"),
        ("doctor",),
        ("settings",),
        ("stack", "stop"),
        ("dashboard", "stop"),
    }
)

_HELP: Final = ("--help", "-h")


def _core_cli() -> click.Group:
    from omnibase_core.cli.cli_commands import cli

    return cli


def command_path(args: Sequence[str], group: click.Group) -> tuple[str, ...]:
    """The command ``args`` name: names walked down the group tree, options skipped.

    The walk stops at the first command that is not a group, so the arguments of a
    command (``delegate "task"``) are never taken for subcommands.
    """
    path: list[str] = []
    ctx = click.Context(group)
    current: click.Command = group
    for word in args:
        if word == "--":
            break
        if word.startswith("-"):
            continue
        if not isinstance(current, click.Group):
            break
        path.append(word)
        child = current.get_command(ctx, word)
        if child is None:
            break  # a word no command answers to stays in the path: refused unless listed
        current = child
    return tuple(path)


def _runs_signed_out(args: Sequence[str], group: click.Group) -> bool:
    if args[:1] == ["--version"]:
        return True
    before_arguments = args[: args.index("--")] if "--" in args else args
    if any(word in _HELP for word in before_arguments):
        return True
    return command_path(args, group) in ALLOWED_SIGNED_OUT


def _signed_in() -> bool:
    """Whether a usable sign-in is stored; any trouble reading or renewing it is no."""
    from omnimarket.nodes.node_onex_sign_in_effect.cli import signed_in_session

    try:
        signed_in_session()
    except Exception:  # fail closed: whatever went wrong, nobody is signed in
        return False
    return True


def hand_over(args: list[str]) -> None:
    """Run omnibase_core's cli with ``args`` as the command line."""
    _core_cli().main(args=args, prog_name="onex")


def main(argv: Sequence[str] | None = None) -> None:
    """The ``onex`` command: refuse unless signed in or on the allow list."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not _runs_signed_out(args, _core_cli()) and not _signed_in():
        click.echo(SIGN_IN_FIRST, err=True)
        sys.exit(1)
    hand_over(args)


if __name__ == "__main__":
    main()
