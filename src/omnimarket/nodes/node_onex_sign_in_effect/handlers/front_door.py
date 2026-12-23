# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a person means by the words after ``onex`` (OMN-26620 AC187, AC193, AC194).

The launcher asks here before it hands a line to omnibase_core's cli. A task typed in
quotes becomes ``onex delegate``, ``onex help`` is the help page, and a word no command
answers to is refused with what to type instead: exit 2, nothing on standard output, and
never a model asked about a single mistyped word.

The first help page is written here too, everyday commands first. omnibase_core reads a
help line that is given by reference only from 0.47.97 on, and a release can pin an older
one, whose own page then shows the reference in place of a sentence.
"""

from __future__ import annotations

import difflib
import re
import shlex
from collections.abc import Iterable, Sequence
from importlib.metadata import EntryPoint, entry_points
from itertools import takewhile
from typing import Final

import click

__all__ = ["EVERYDAY", "OwnHelp", "help_page", "meant", "refuse_unknown_word"]

#: The first help page's commands, in the order a person meets them; ``--all`` adds the rest.
EVERYDAY: Final[dict[str, str]] = {
    "delegate": "Send one task to your models and print the answer.",
    "models": "List, add and test the models onex can use.",
    "setup": "Set up this computer for onex.",
    "delegation": "Turn Claude Code delegation on or off.",
    "dashboard": "Start, stop or open your onex dashboard.",
    "metering": "Show what your delegated tasks used and saved.",
    "doctor": "Check this computer and say what needs fixing.",
    "login": "Sign in to OmniNode.",
    "logout": "Sign out of OmniNode on this computer.",
    "settings": "Show your account, environment and dashboard address.",
    "update": "Update onex; your settings and login stay.",
    "uninstall": "Remove onex from this computer.",
}

_START: Final = (
    ("onex", "open the onex TUI"),
    ('onex "explain app.py"', "run one task and print the answer"),
    ("onex setup", "set up this computer"),
)
#: Below this likeness a word is no typo of a command: "test" is not "tenant".
_TYPO: Final = 0.7
_REFERENCE: Final = re.compile(r"[\w.]+:[\w.]+")
_NEVER_CUT: Final = 10_000


def _context(group: click.Group) -> click.Context:
    return click.Context(group, info_name="onex")


def _split(args: Sequence[str], group: click.Group) -> tuple[list[str], list[str]]:
    """onex's own flags at the start of the line, and the line from its first word on."""
    own = {"--all"}
    for option in group.get_params(_context(group)):
        own.update(option.opts)
    count = next((i for i, word in enumerate(args) if word not in own), len(args))
    return list(args[:count]), list(args[count:])


def _known(word: str, group: click.Group) -> bool:
    """Whether a command answers to ``word``, one the help page leaves out included."""
    ctx = _context(group)
    return word in group.list_commands(ctx) or group.get_command(ctx, word) is not None


def _nearest(word: str, group: click.Group) -> str | None:
    """The listed command ``word`` was most likely meant to be."""
    listed = group.list_commands(_context(group))
    near = difflib.get_close_matches(word.lower(), listed, n=1, cutoff=_TYPO)
    return near[0] if near else None


def _command_in_quotes(text: str, group: click.Group) -> str | None:
    """The command line ``text`` is, when it is one typed in quotes and not a task.

    "models list" and "doctor --json" are; "update the readme" only starts with the name
    of a command.
    """
    first, *rest = text.split()
    name = first if _known(first, group) else _nearest(first, group)
    if name is None or not rest:
        return None
    after = text.strip()[len(first) :]
    if not rest[0].startswith("-"):
        command = group.get_command(_context(group), name)
        if not isinstance(command, click.Group):
            return None
        if not _known(rest[0], command):
            # "modles lst" is one too, both words mistyped; with more words it is a task.
            near = _nearest(rest[0], command)
            if near is None or not all(word.startswith("-") for word in rest[1:]):
                return None
            after = after.replace(rest[0], near, 1)
    return f"onex {name}{after}"


def meant(args: Sequence[str], group: click.Group) -> list[str]:
    """``args`` with a task in quotes, and ``onex help``, written as what they stand for."""
    flags, words = _split(args, group)
    if not words or {"--help", "--version"} & set(flags):
        return list(args)
    first, *rest = words
    if first == "help":
        return [*flags, *rest, "--help"]
    if len(first.split()) > 1 and _command_in_quotes(first, group) is None:
        # After ``--`` a task that starts with a dash is still text.
        return [*flags, "delegate", *rest, "--", first]
    return list(args)


def refuse_unknown_word(args: Sequence[str], group: click.Group) -> None:
    """Say what to type when the first word is no command.

    Raises:
        click.UsageError: exit code 2, shown on standard error.
    """
    _, words = _split(args, group)
    first = words[0] if words else ""
    # Nothing typed, or an option onex does not have: click says so itself.
    if not first.strip() or first.startswith("-") or _known(first, group):
        return
    raise click.UsageError(_what_to_type(words, group), ctx=_context(group))


def _what_to_type(words: Sequence[str], group: click.Group) -> str:
    first = words[0]
    if len(first.split()) > 1 and (line := _command_in_quotes(first, group)):
        return (
            f"'{first}' looks like a command. Run it without the quotes: {line}\n"
            f"To send it as a task: onex delegate {shlex.quote(first)}"
        )
    said = f"No such command '{first}'."
    if near := _nearest(first, group):
        return f"{said} Did you mean '{near}'?"
    task = list(takewhile(lambda word: not word.startswith("-"), words))
    if len(task) == 1:
        return f"{said} To send it as a task: onex delegate {shlex.quote(first)}"
    line = shlex.join(["onex", " ".join(task), *words[len(task) :]])
    return f"{said} To send it as a task, use quotes: {line}"


def help_page(args: Sequence[str], group: click.Group) -> str | None:
    """onex's help page when ``args`` ask for it, or None when a command answers."""
    flags, _ = _split(args, group)
    if "--version" in flags or "--help" not in flags:
        return None
    return _page(group, everything="--all" in flags)


class OwnHelp(click.Context):
    """Shows onex's page where omnibase_core shows its own: for bare ``onex`` where no
    terminal can show the onex TUI."""

    def get_help(self) -> str:
        assert isinstance(self.command, click.Group)
        return _page(self.command, everything=False)


def _page(group: click.Group, *, everything: bool) -> str:
    from omnibase_core.models.cli.model_cli_command_surface import (
        customer_command_names,
        operator_switch_on,
    )

    ctx = _context(group)
    listed = group.list_commands(ctx)
    more = [name for name in listed if name not in EVERYDAY]
    customer = customer_command_names()
    everything = everything or operator_switch_on()
    out = ctx.make_formatter()
    out.write_usage("onex", '[OPTIONS] ["TASK" | COMMAND [ARGS]...]')
    out.write_paragraph()
    with out.indentation():
        out.write_text("onex sends coding tasks to the model that fits them.")
    with out.section("Start here"):
        out.write_dl(_START)
    with out.section("Everyday commands"):
        out.write_dl([(name, EVERYDAY[name]) for name in EVERYDAY if name in listed])
    if everything:
        for title, names in (
            ("More commands", [name for name in more if name in customer]),
            ("Developer commands", [name for name in more if name not in customer]),
        ):
            if names:
                with out.section(title):
                    out.write_dl(_sentences(names, group))
    with out.section("Options"):
        records = [option.get_help_record(ctx) for option in group.get_params(ctx)]
        out.write_dl([record for record in records if record])
    out.write_paragraph()
    if not everything:
        out.write_text("More commands: onex --help --all")
    out.write_text("About one command: onex COMMAND --help")
    return out.getvalue().rstrip("\n")


def _sentences(names: Iterable[str], group: click.Group) -> list[tuple[str, str]]:
    """Each command and its first sentence in full, without importing one that declares it."""
    declared = {entry.name: entry for entry in entry_points(group="onex.cli.help")}
    rows = []
    for name in names:
        line = _declared_line(declared.get(name))
        command = (
            group.get_command(_context(group), name)
            if line is None
            else click.Command(name, help=line)
        )
        if command is not None and not command.hidden:
            rows.append((name, command.get_short_help_str(_NEVER_CUT)))
    return rows


def _declared_line(entry: EntryPoint | None) -> str | None:
    """The help a package declares for its command, or None to ask the command itself.

    A package built before OMN-24239 gives the text; later ones name it by reference.
    """
    if entry is None:
        return None
    if not _REFERENCE.fullmatch(entry.value):
        return entry.value
    try:
        line = entry.load()
    except (ImportError, AttributeError):
        return None
    return line if isinstance(line, str) else None
