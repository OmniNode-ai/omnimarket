# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex completion zsh|bash|fish``: a script that lets Tab finish onex's commands
(OMN-26620 AC225).

The script holds the names of the help pages itself, so Tab answers at once. click's own
completion starts onex at every press of Tab.

One table serves the three shells: what can follow each line of commands, and what can
follow each option that takes a value. Where onex has nothing to offer, the shell offers
file names as it does everywhere else.
"""

from __future__ import annotations

import re
import shlex
from typing import Final, NamedTuple

import click

from omnimarket.nodes.node_onex_sign_in_effect.handlers.front_door import shown

__all__ = ["completion_command", "script"]

_NEVER_CUT: Final = 10_000
#: A word every shell takes as it is.
_PLAIN: Final = re.compile(r"[\w.-]+")

_SET_UP: Final = {
    "zsh": (
        "onex completion zsh > ~/.onex.zsh",
        "echo 'source ~/.onex.zsh' >> ~/.zshrc",
    ),
    "bash": (
        "onex completion bash > ~/.onex.bash",
        "echo 'source ~/.onex.bash' >> ~/.bashrc",
    ),
    "fish": ("onex completion fish > ~/.config/fish/completions/onex.fish",),
}

_ZSH: Final = """\
#compdef onex
@HEAD@
(( $+functions[compdef] )) || { autoload -Uz compinit && compinit -i }
_onex() {
  local at=onex wants= given= word
  local -a offers options
  for word in ${words[2,CURRENT-1]}; do
    if [[ -n $wants ]]; then wants=; continue; fi
    case "$at $word" in
      @LINES@) at="$at $word" ;;
      @VALUES@) wants="$at $word" ;;
      *) [[ $word == -* ]] || given=1 ;;
    esac
  done
  case ${wants:-$at} in
@TABLE@
  esac
  [[ -n $given || $PREFIX == -* || $#offers -eq 0 ]] && offers=($options)
  if (( $#offers )); then _describe -V onex offers; else _files; fi
}
if [[ $funcstack[1] == _onex ]]; then _onex; else compdef _onex onex; fi
"""

_BASH: Final = """\
@HEAD@
_onex() {
  local at=onex wants= given= word offers= options=
  for word in "${COMP_WORDS[@]:1:COMP_CWORD-1}"; do
    if [ -n "$wants" ]; then wants=; continue; fi
    case "$at $word" in
      @LINES@) at="$at $word" ;;
      @VALUES@) wants="$at $word" ;;
      *) [ "${word#-}" != "$word" ] || given=1 ;;
    esac
  done
  case "${wants:-$at}" in
@TABLE@
  esac
  word=${COMP_WORDS[COMP_CWORD]}
  if [ -n "$given" ] || [ "${word#-}" != "$word" ]; then offers=; fi
  COMPREPLY=($(compgen -W "${offers:-$options}" -- "$word"))
}
complete -o default -F _onex onex
"""

_FISH: Final = """\
@HEAD@
function __onex_offers
    set -l at onex
    set -l wants
    set -l given
    set -l offers
    set -l options
    set -l line (commandline -opc)
    set -l now (commandline -ct)
    set -e line[1]
    for word in $line
        if test -n "$wants"
            set wants
            continue
        end
        switch "$at $word"
            case @LINES@
                set at "$at $word"
            case @VALUES@
                set wants "$at $word"
            case '*'
                string match -q -- '-*' "$word"; or set given 1
        end
    end
    test -n "$wants"; and set at $wants
    switch "$at"
@TABLE@
    end
    if test -n "$given"; or string match -q -- '-*' "$now"; or test (count $offers) -eq 0
        set offers $options
    end
    if test (count $offers) -gt 0
        printf '%s\\n' $offers
    else
        __fish_complete_path "$now"
    end
end
complete -c onex -f -a '(__onex_offers)'
"""


class _Place(NamedTuple):
    """What can follow one line, each word with its sentence."""

    words: dict[str, str]
    options: dict[str, str]


def _choices(param: click.Parameter, ctx: click.Context) -> dict[str, str]:
    """The words a parameter takes, when it takes only certain ones."""
    if not isinstance(param.type, click.Choice):
        return {}
    return {item.value: "" for item in param.shell_complete(ctx, "")}


def _places(group: click.Group) -> dict[str, _Place]:
    """What can follow each line a person can type, read from the commands themselves."""
    found: dict[str, _Place] = {}

    def look(line: str, ctx: click.Context, words: dict[str, str]) -> None:
        options: dict[str, str] = {}
        first = True
        for param in ctx.command.get_params(ctx):
            if isinstance(param, click.Option):
                if param.hidden:
                    continue
                names = [
                    n for n in (*param.opts, *param.secondary_opts) if n[:2] == "--"
                ]
                # As a command says its own: the first sentence.
                about = click.Command(None, help=param.help)
                said = about.get_short_help_str(_NEVER_CUT)
                options |= dict.fromkeys(names, said)
                if not (param.is_flag or param.count):
                    for name in names:
                        found[f"{line} {name}"] = _Place(_choices(param, ctx), {})
            elif first:
                first, words = False, words | _choices(param, ctx)
        found[line] = _Place(words, options)
        if isinstance(ctx.command, click.Group):
            for name in words:
                child = ctx.command.get_command(ctx, name)
                if child is not None:
                    below = click.Context(child, parent=ctx, info_name=name)
                    look(f"{line} {name}", below, _listed(below))

    top = click.Context(group, info_name="onex")
    look("onex", top, shown(group))
    return found


def _listed(ctx: click.Context) -> dict[str, str]:
    """The subcommands the help page of a group names, each with its sentence."""
    group = ctx.command
    if not isinstance(group, click.Group):
        return {}
    commands = (
        (name, group.get_command(ctx, name)) for name in group.list_commands(ctx)
    )
    return {
        name: command.get_short_help_str(_NEVER_CUT)
        for name, command in commands
        if command is not None and not command.hidden
    }


def _head(shell: str) -> str:
    return "\n".join(
        [
            f"# Tab finishes onex's commands in {shell}. To set it up, run:",
            *(f"#   {line}" for line in _SET_UP[shell]),
            "# After an update of onex, run the first line again.",
        ]
    )


def script(shell: str, group: click.Group) -> str:
    """The script for ``shell``, with every command and option of ``group``."""
    places = _places(group)

    def row(name: str, words: dict[str, str]) -> str:
        """One variable of the table: in bash the words alone, else with their sentences."""
        plain = {word: said for word, said in words.items() if _PLAIN.fullmatch(word)}
        if shell == "bash":
            return f"{name}={shlex.quote(' '.join(plain))}"
        between = ":" if shell == "zsh" else "\t"
        rows = [
            shlex.quote(word + (between + said.replace("\\", " ") if said else ""))
            for word, said in plain.items()
        ]
        return (
            f"{name}=({' '.join(rows)})"
            if shell == "zsh"
            else f"set {name} {' '.join(rows)}"
        )

    table = []
    for line, place in places.items():
        rows = [
            row(name, words)
            for name, words in (("offers", place.words), ("options", place.options))
            if words
        ]
        if not rows:
            continue
        if shell == "fish":
            table.append(f"        case {shlex.quote(line)}")
            table.extend(f"            {one}" for one in rows)
        else:
            table.append(f"    {shlex.quote(line)}) {' '.join(rows)} ;;")
    between = " " if shell == "fish" else "|"
    lines = [line for line in places if line.split()[-1][0] != "-" and line != "onex"]
    values = [line for line in places if line.split()[-1][0] == "-"]
    text = {"zsh": _ZSH, "bash": _BASH, "fish": _FISH}[shell]
    for mark, with_what in (
        ("@HEAD@", _head(shell)),
        ("@LINES@", between.join(map(shlex.quote, lines)) or "''"),
        ("@VALUES@", between.join(map(shlex.quote, values)) or "''"),
        ("@TABLE@", "\n".join(table)),
    ):
        text = text.replace(mark, with_what, 1)
    return text


_HELP: Final = "\n\n".join(
    (
        "Print a script that lets Tab finish onex's commands.",
        *(
            "\b\n" + "\n".join([f"{shell}:", *(f"  {line}" for line in lines)])
            for shell, lines in _SET_UP.items()
        ),
        "Then open a new terminal window. After an update of onex, run the first line "
        "again.",
    )
)


@click.command("completion", help=_HELP, no_args_is_help=True)
@click.argument("shell", type=click.Choice(list(_SET_UP)))
@click.pass_context
def completion_command(ctx: click.Context, shell: str) -> None:
    group = ctx.find_root().command
    if isinstance(group, click.Group):
        click.echo(script(shell, group), nl=False)
