# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The customer ``onex`` launcher: sign in first, then every command (OMN-25070 amendment 8).

``omninode-onex`` points ``onex`` here. The launcher checks the stored sign-in once,
before any command runs, and then hands over to omnibase_core's cli. Signed out, every
command refuses with one sentence and a non-zero exit, except the commands a person
needs to get signed in, get out, or fix their install; those are matched by their full
command path, so allowing ``plugins uninstall`` does not allow the rest of ``plugins``.

The check applies only while the node contract's cloud sign-in setting
(``config.sign_in``) is true (default false, OMN-27282); with it false every command is handed over and a command
that needs a cloud credential asks for its own. With it true, ``cloud delegate`` also runs
when a machine credential or an API key is present. The check fails closed: it does not look at the package version, and a stored sign-in
that cannot be read or renewed refuses with the same sentence, never a traceback.
The contract's ``require_browser_login`` (default false, OMN-26044) makes an API key a complete sign-in: with
it false the key sign-in commands run signed out and a stored key or the contract's variable passes the check.
``python -m omnibase_core.cli.cli_commands`` does not pass through here and stays as it was.

Before the check, the line is read by ``handlers/front_door.py`` (OMN-26620 AC193): a task
in quotes becomes ``delegate``, which the check then covers, and the help page is onex's own.
``onex doctor`` and ``onex health`` show their result through ``omnimarket.handlers.doctor_view``.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from typing import Final

import click

from omnimarket.handlers.adapter_run_environment import (
    run_environment,
    set_run_environment,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.environment_choice import (
    EnvironmentFlagError,
    badge_for,
    take_environment_flags,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.front_door import (
    OwnHelp,
    help_page,
    meant,
    refuse_unknown_word,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_settings import (
    browser_login_required,
)

__all__ = [
    "ALLOWED_SIGNED_OUT",
    "KEY_SIGN_IN",
    "SIGN_IN_FIRST",
    "hand_over",
    "main",
    "resolve",
]

SIGN_IN_FIRST: Final = "Sign in first: run onex login."

#: The one command that needs no person when a machine credential or API key is present.
CLOUD_DELEGATE: Final[tuple[str, ...]] = ("cloud", "delegate")

#: The commands that sign a machine in with an API key (OMN-26044). They run signed out unless the node
#: contract's ``require_browser_login`` is true: that is how a key becomes a sign-in.
KEY_SIGN_IN: Final[frozenset[tuple[str, ...]]] = frozenset(
    {("cloud", "login"), ("auth", "login")}
)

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


def _core_cli() -> click.Group:
    from omnibase_core.cli.cli_commands import cli

    from omnimarket.handlers.doctor_view import with_own_checks

    group = with_own_checks(cli)
    group.context_class = OwnHelp
    return group


def _answers_alone(command: click.Command, ctx: click.Context) -> frozenset[str | None]:
    """The names of the flags that make click answer and stop: its help flag and ``--version``."""
    help_option = command.get_help_option(ctx)
    return frozenset({"version", help_option.name if help_option else None})


def resolve(args: Sequence[str], group: click.Group) -> tuple[tuple[str, ...], bool]:
    """The command ``args`` name, and whether click itself would answer them with help or the version.

    Click parses each level with that command's own parser, so an option's value is its
    value (``--model -h`` asks for no help, ``settings --environment dev`` names no
    command ``dev``) and only a real ``--help`` or ``--version`` flag counts. The walk
    stops at the first command that is not a group, so the arguments of a command are never
    taken for subcommands. A word no command answers to stays in the path, so it is
    refused unless the path is listed.
    """
    path: list[str] = []
    rest = list(args)
    command: click.Command = group
    ctx = click.Context(group, info_name="onex")
    while True:
        try:
            _, words, seen = command.make_parser(ctx).parse_args(list(rest))
        except click.ClickException:
            # Click cannot read this level's options: it will refuse the line itself and run
            # nothing. Bare onex is not named by a line it cannot read, so that is refused here.
            return (tuple(path) or ("?",)), False
        if any(option.name in _answers_alone(command, ctx) for option in seen):
            return tuple(path), True
        if not isinstance(command, click.Group) or not words:
            return tuple(path), False
        name = words[0]
        path.append(name)
        child = command.get_command(ctx, name)
        if child is None:
            return tuple(path), False
        command, rest = child, words[1:]
        ctx = click.Context(command, parent=ctx, info_name=name)


def _runs_signed_out(args: Sequence[str], group: click.Group) -> bool:
    path, asks_for_help = resolve(args, group)
    if path in KEY_SIGN_IN and not browser_login_required():
        return True
    return asks_for_help or path in ALLOWED_SIGNED_OUT


def _gate_applies() -> bool:
    """Whether the contract requires a cloud sign-in for local commands; unreadable means yes."""
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_settings import (
        account_optional_for_local_use,
        read_sign_in_settings,
    )

    try:
        if account_optional_for_local_use():
            return False
        return read_sign_in_settings().require_cloud_sign_in_for_local_commands
    except Exception:  # fail closed: a contract that cannot be read keeps the gate on
        return True


def _cloud_delegate_credential_present() -> bool:
    """Whether a machine credential or the contract's API key variable is set."""
    import os
    from pathlib import Path

    from omnibase_infra.gateway.client.store_gateway_credential import (
        StoreGatewayCredential,
    )

    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_settings import (
        read_sign_in_settings,
    )

    try:
        if os.environ.get(read_sign_in_settings().cloud_delegate_api_key_env_var):
            return True
        StoreGatewayCredential(onex_home=Path.home() / ".onex").load_read_credential()
    except Exception:
        return False
    return True


def _api_key_signs_in() -> bool:
    """Whether an API key is a complete sign-in here (the contract allows it and a key is present)."""
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.api_key_sign_in import (
        api_key_sign_in_present,
    )

    return api_key_sign_in_present()


def _signed_in() -> bool:
    """Whether a usable sign-in is stored; any trouble reading or renewing it is no."""
    from omnimarket.nodes.node_onex_sign_in_effect.cli import signed_in_session

    try:
        signed_in_session()
    except Exception:  # fail closed: whatever went wrong, nobody is signed in
        return False
    return True


def _take_environment(args: list[str]) -> list[str]:
    """Take ``--dev``/``--staging`` off the line into ``ONEX_ENV``; label a CLI run off prod.

    The label goes to stderr, so ``--json`` output stays one object. Bare ``onex``
    (the onex TUI) shows the environment in its own header instead.
    """
    rest, flagged = take_environment_flags(args)
    if flagged is not None:
        set_run_environment(flagged)
    current = run_environment()
    if (
        current
        and badge_for(current)
        and rest
        and rest[0] not in ("tui",)
        and _person_reads_stderr()
    ):
        click.echo(f"[{badge_for(current)}] onex is using {current}.", err=True)
    return rest


def _person_reads_stderr() -> bool:
    """Whether stderr is a terminal. The onex TUI and scripts read a child's stderr
    with its stdout, so a label there would break the JSON they parse."""
    try:
        return sys.stderr.isatty()
    except (AttributeError, ValueError):
        return False


def hand_over(args: list[str]) -> None:
    """Run omnibase_core's cli with ``args`` as the command line."""
    _core_cli().main(args=args, prog_name="onex")


def main(argv: Sequence[str] | None = None) -> None:
    """The ``onex`` command: refuse unless signed in or on the allow list."""
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        args = _take_environment(args)
    except EnvironmentFlagError as exc:
        click.echo(str(exc), err=True)
        sys.exit(2)
    if "delegate" in args[:2] and "--help" not in args:
        from omnimarket.handlers import task_context

        task_context.connect()  # what the onex TUI gives with a task (AC201)
    if args[:1] == ["delegate"] and "--help" not in args:
        # Loading onex takes seconds; the code of the model call loads beside it (OMN-26620 AC198).
        from omnimarket.handlers import model_process, run_progress

        run_progress.connect()
        model_process.load_ahead()
    group = _core_cli()
    args = meant(args, group)
    page = help_page(args, group)
    if page is not None:
        click.echo(page)
        return
    if _gate_applies() and not _runs_signed_out(args, group) and not _signed_in():
        path, _ = resolve(args, group)
        cloud = path == CLOUD_DELEGATE and _cloud_delegate_credential_present()
        # OMN-26044: an API key is a complete sign-in, no browser
        if not cloud and not _api_key_signs_in():
            click.echo(SIGN_IN_FIRST, err=True)
            sys.exit(1)
    try:
        refuse_unknown_word(args, group)
    except click.UsageError as refused:
        refused.show()
        sys.exit(refused.exit_code)
    hand_over(args)


if __name__ == "__main__":
    main()
