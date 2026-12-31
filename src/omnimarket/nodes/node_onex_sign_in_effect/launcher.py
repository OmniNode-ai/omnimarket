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
A ``-`` beside the task asks for the text that is piped in (AC208).
"""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

import click

from omnimarket.handlers.adapter_run_environment import set_run_environment
from omnimarket.nodes.node_onex_sign_in_effect.handlers.environment_choice import (
    EnvironmentFlagError,
    take_environment_flags,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.front_door import (
    OwnHelp,
    help_page,
    meant,
    refuse_unknown_word,
    without_dash,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.handler_environment_label import (
    HandlerEnvironmentLabel,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_settings import (
    browser_login_required,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_environment_label import (
    ModelEnvironmentLabelRequest,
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
        ("completion",),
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


def _take_environment(
    args: list[str], environment_label: HandlerEnvironmentLabel
) -> list[str]:
    """Take ``--dev``/``--staging`` off the line into ``ONEX_ENV``; label a CLI run off prod.

    The label goes to stderr, so ``--json`` output stays one object.
    """
    rest, flagged = take_environment_flags(args)
    if flagged is not None:
        set_run_environment(flagged)
    label = environment_label.handle(
        ModelEnvironmentLabelRequest(
            words=tuple(rest), person_reads=_person_reads_stderr()
        )
    )
    if label.line:
        click.echo(label.line, err=True)
    return rest


def _person_reads_stderr() -> bool:
    """Whether stderr is a terminal. The onex TUI and scripts read a child's stderr
    with its stdout, so a label there would break the JSON they parse."""
    try:
        return sys.stderr.isatty()
    except (AttributeError, ValueError):
        return False


def _runs_a_task(args: Sequence[str]) -> bool:
    """Whether the line runs a task, as far as it shows before the commands are loaded:
    ``delegate``, a task in quotes, for no command's name has a space in it, or a ``-``,
    which asks for the piped text."""
    if "--help" in args:
        return False

    def quoted(word: str) -> bool:
        return len(word.split()) > 1

    # A task may itself start with a dash.
    first = next((word for word in args if quoted(word) or word[:1] != "-"), "")
    return "delegate" in args[:2] or quoted(first) or "-" in args


def _with_piped_text(args: list[str], group: click.Group) -> list[str]:
    """The line to run. A ``-`` beside the task asks for the piped text, which then goes
    along with it (OMN-26620 AC208). Without one it stays behind, and a person is told.

    Raises:
        click.UsageError: the text cannot go along.
    """
    from omnimarket.handlers import piped_text

    person = _person_reads_stderr()
    line = without_dash(args, group)
    if line is not None:
        piped_text.take(line, person=person)
        return line
    reads_it = {"-", "--prompt-file=-"} & set(args)  # the task itself
    if person and not reads_it and piped_text.waits():
        click.echo(piped_text.NOT_SENT, err=True)
    return args


def _say_too_long(args: Sequence[str]) -> None:
    """Why no model answered, when the task was too long for each one (OMN-26620 AC208).
    The commands of delegation say that it failed, and not this."""
    from omnimarket.handlers import piped_text, task_context

    if task_context.was_too_long() and (
        _person_reads_stderr() or not piped_text.READ_BY_A_PROGRAM & set(args)
    ):
        click.echo(piped_text.TOO_LONG, err=True)


def _keep_run_here(args: Sequence[str]) -> None:
    """Keep a ``delegate`` run in this process when another one could not serve it.

    Only a script that asks for the machine output, and gave this run nothing else,
    leaves it to ``delegate`` to move the run (OMN-20288).
    """
    if args[:1] != ["delegate"]:
        return
    from omnimarket.handlers import piped_text, run_progress, task_context

    if (
        run_progress.heard()
        or task_context.given()
        or not piped_text.READ_BY_A_PROGRAM & set(args)
    ):
        from omnimarket.handlers.delegate_in_this_process import keep_run_here

        keep_run_here()


def hand_over(args: list[str]) -> None:
    """Run omnibase_core's cli with ``args`` as the command line."""
    _core_cli().main(args=args, prog_name="onex")


def _settings_trouble() -> str:
    """What to say about settings that are there and cannot be used; empty when all is well."""
    import yaml
    from omnibase_core.cli.cli_user_config import user_config_path

    from omnimarket.handlers.cli_failure import say, shown_path

    config = user_config_path()
    try:
        told = yaml.safe_load(config.read_text(encoding="utf-8"))
    except (FileNotFoundError, NotADirectoryError):
        return ""
    except OSError:
        return say("cli_failed_read_file", file=shown_path(config))
    except (ValueError, yaml.YAMLError):
        told = "damaged"
    if told is None or isinstance(told, dict):
        return ""
    return say("cli_failed_damaged_file", file=shown_path(config))


def _say_what_broke(error: Exception) -> None:
    """Plain words for a person, and the whole error in the log (OMN-26620 AC9)."""
    from omnimarket.handlers.cli_failure import log_detail, say
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_cloud_call_failure import (
        HandlerCloudCallFailure,
    )

    failure = HandlerCloudCallFailure()  # an error can quote a typed address
    log_detail("onex", failure.kept(error))
    sentence = _settings_trouble() or say("cli_failed_unexpected")
    click.echo(f"Error: {sentence}", err=True)


def main(argv: Sequence[str] | None = None) -> None:
    """The ``onex`` command. What nobody expected ends in plain words, not a traceback."""
    try:
        _main(argv)
    except click.ClickException as refused:
        refused.show()
        sys.exit(refused.exit_code)
    except Exception as error:
        _say_what_broke(error)
        sys.exit(1)


def _main(argv: Sequence[str] | None) -> None:
    """Refuse unless signed in or on the allow list, then run the command."""
    args = list(sys.argv[1:] if argv is None else argv)
    environment_label = HandlerEnvironmentLabel()
    try:
        args = _take_environment(args, environment_label)
    except EnvironmentFlagError as exc:
        click.echo(str(exc), err=True)
        sys.exit(2)
    if not _runs_a_task(args):
        _run(args, a_task=False)
        return
    from omnimarket.handlers.tool_environment_swap import hold_while_it_runs

    with hold_while_it_runs(Path(sys.prefix)) as same:
        if (
            not same and argv is None
        ):  # an update came first: once more, with the new onex
            from omnimarket.handlers.onex_launcher import onex_argv

            onex = onex_argv()
            os.execv(onex[0], [*onex, *sys.argv[1:]])
        _run(args, a_task=True)


def _refuse_damaged_settings() -> None:
    """A task reads the settings in another package, which would show the raw error (AC9)."""
    if trouble := _settings_trouble():
        raise click.ClickException(trouble)


def _run(args: list[str], *, a_task: bool) -> None:
    if a_task:
        from omnimarket.handlers import task_context

        task_context.connect()  # what the onex TUI gives with a task (AC201)
        if args[0] != "cloud":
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
        if a_task:
            args = _with_piped_text(args, group)
    except click.UsageError as refused:
        refused.show()
        sys.exit(refused.exit_code)
    except KeyboardInterrupt:  # while it waited for the piped text
        sys.exit(130)
    if a_task:
        _refuse_damaged_settings()
        _keep_run_here(args)
    try:
        hand_over(args)
    except SystemExit as ended:
        if a_task and ended.code:
            _say_too_long(args)
        raise


if __name__ == "__main__":
    main()
