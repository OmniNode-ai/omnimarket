# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex completion`` lets Tab finish onex's commands (OMN-26620 AC225).

click can complete too, but it starts onex at every press of Tab, which takes over a
second. The script of this command holds the names itself.

Failure modes, listed before the code:

T1  a command, a subcommand or an option of the help pages is missing from the script, or
    the script offers one that no page names (a developer's, a hidden or a removed one)
T2  Tab starts onex
T3  the shell prints an error when it loads the script: zsh as macOS sets it up has no
    completion system loaded, and macOS brings bash 3.2
T4  where a file or a choice has to follow (``--prompt-file``), Tab offers commands
T5  Tab offers a word where it cannot stand: a second provider after the first
T6  a quote, a ``$`` or a backtick in a sentence breaks the script, or runs something
T7  a missing or a wrong shell name leaves words in the file the person writes
T8  nobody finds the command: the help pages do not name it, or it asks for a sign-in
T9  the script holds something of the computer it was printed on
"""

from __future__ import annotations

import os
import re
import select
import shlex
import shutil
import subprocess
import time
from functools import cache
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_onex_sign_in_effect import launcher
from omnimarket.nodes.node_onex_sign_in_effect.cli_completion import (
    completion_command,
    script,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.front_door import help_page

pytestmark = pytest.mark.unit

SHELLS = ["zsh", "bash"]
#: Where the tests run on Linux there is no zsh, so its cases stand among the proofs that
#: need a real Mac.
AT_A_PROMPT = [pytest.param("zsh", marks=pytest.mark.release_proof), "bash"]


@pytest.fixture(autouse=True)
def _a_person(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A home of its own, and not the developer's view the other tests run in."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ONEX_CLI_SHOW_ALL_COMMANDS", raising=False)


@cache
def _group() -> click.Group:
    return launcher._core_cli()


@cache
def _script(shell: str) -> str:
    return script(shell, _group())


# -- the names, compared with the help pages -----------------------------------


def _on_the_page(page: str) -> tuple[set[str], set[str]]:
    """The commands and the options a help page names."""
    commands: set[str] = set()
    options: set[str] = set()
    title = ""
    for line in page.splitlines():
        if re.fullmatch(r"\S.*:", line):
            title = line
        elif "ommands" in title and (row := re.match(r"  ([a-z][\w-]*)(?: |$)", line)):
            commands.add(row[1])
        elif title == "Options:" and re.match(r"  -", line):
            options.update(re.findall(r"--[a-z][\w-]*", line.strip().split("  ")[0]))
    return commands, options


def _pages() -> dict[str, tuple[set[str], set[str]]]:
    """Every line of commands a person can type, with what its help page names: one page
    leads to the next."""
    root = help_page(["--help", "--all"], _group())
    assert root is not None
    found = {"onex": _on_the_page(root)}
    todo = ["onex"]
    while todo:
        line = todo.pop()
        for name in found[line][0]:
            below = f"{line} {name}"
            asked = [*below.split()[1:], "--help"]
            if below == "onex models":  # its page names the others with --all
                asked.append("--all")
            done = CliRunner().invoke(_group(), asked)
            assert done.exit_code == 0, done.output
            found[below] = _on_the_page(done.output)
            todo.append(below)
    return found


def _offers(lines: list[str], last: str) -> dict[str, set[str]]:
    """What the bash script offers behind each line, with ``last`` begun."""
    asked = "\n".join(
        f'COMP_WORDS=({line} "{last}"); COMP_CWORD={len(line.split())}; _onex; '
        f'echo "{line}|${{COMPREPLY[*]}}"'
        for line in lines
    )
    done = subprocess.run(
        ["/bin/bash", "-c", f"{_script('bash')}\n{asked}"],
        capture_output=True,
        text=True,
        check=True,
        env={"PATH": "/nonexistent"},
    )
    assert done.stderr == ""
    rows = (row.split("|") for row in done.stdout.splitlines())
    return {line: set(words.split()) for line, words in rows}


def test_ac225_tab_offers_every_command_of_the_help_pages() -> None:
    """T1, T2: no program is on the path of that shell, onex least of all."""
    pages = {line: commands for line, (commands, _) in _pages().items() if commands}
    assert {"onex", "onex models", "onex dashboard", "onex plugins"} <= set(pages)
    assert {"delegate", "models", "completion"} <= pages["onex"]
    assert _offers(list(pages), "") == pages


def test_ac225_tab_offers_every_option_of_the_help_pages() -> None:
    """T1."""
    pages = {line: options for line, (_, options) in _pages().items()}
    assert {"--json", "--prompt-file"} <= pages["onex delegate"], "the positive control"
    assert _offers(list(pages), "-") == pages


def _held(shell: str) -> dict[str, tuple[set[str], set[str]]]:
    """The commands and the options that the script itself holds for each line."""
    head, rows, mark = {
        "zsh": (r" +('onex[^']*'|onex\))", r"(\w+)=\((.*?)\)(?= options=\(| ;;$)", ":"),
        "fish": (
            r" +case ('onex[^']*'$|onex$)",
            r"^ +set (offers|options) (.*)$",
            "\t",
        ),
    }[shell]
    found: dict[str, tuple[set[str], set[str]]] = {}
    line = ""
    for row in _script(shell).splitlines():
        if at := re.match(head, row):
            line = at[1].strip("')")
        for kind, words in re.findall(rows, row):
            names = {word.partition(mark)[0] for word in shlex.split(words)}
            found.setdefault(line, (set(), set()))[kind == "options"].update(names)
    return found


@pytest.mark.parametrize("shell", ["zsh", "fish"])
def test_ac225_zsh_and_fish_get_the_names_of_the_help_pages(shell: str) -> None:
    """T1: read in the script, because not every computer has these shells."""
    held = _held(shell)
    for line, (commands, options) in _pages().items():
        offered, optional = held[line]
        assert optional == options, line
        if commands:
            assert offered == commands, line


# -- a real shell and a real Tab -----------------------------------------------


def _after_tab(shell: str, typed: str, folder: Path, text: str) -> tuple[str, str]:
    """What the shell printed while it started, and what onex was given once a person
    typed ``typed`` and pressed enter. ``onex`` is a function of that shell here."""
    program = shutil.which(shell, path="/bin:/usr/bin")
    if program is None:
        missing = f"{shell} is not on this computer"
        if os.environ.get("ONEX_E2E_REQUIRE_COMPLETE") == "1":
            pytest.fail(missing)
        pytest.skip(missing)
    (folder / "onex-tab").write_text(text)
    (folder / "notes.txt").write_text("notes")
    start = folder / (".zshrc" if shell == "zsh" else "bashrc")
    start.write_text(
        "source ./onex-tab\n"
        """onex() { printf 'GOT:'; printf '[%s]' "$@"; echo; }\n"""
        "PS1='READY>'\n"
    )
    with_start = {"zsh": ["-i"], "bash": ["--noprofile", "--rcfile", "bashrc", "-i"]}
    ours, theirs = os.openpty()
    child = subprocess.Popen(
        [program, *with_start[shell]],
        stdin=theirs,
        stdout=theirs,
        stderr=theirs,
        cwd=folder,
        start_new_session=True,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(folder),
            "ZDOTDIR": str(folder),
            "TERM": "xterm",
            "INPUTRC": "/dev/null",
        },
    )
    os.close(theirs)
    seen = ""

    def until(pattern: str) -> re.Match[str]:
        nonlocal seen
        limit = time.monotonic() + 20
        while not (found := re.search(pattern, seen)):
            assert time.monotonic() < limit, seen
            if select.select([ours], [], [], 0.2)[0]:
                seen += os.read(ours, 65536).decode(errors="replace")
        return found

    try:
        started = seen[: until(r"READY>").start()]
        os.write(ours, f"{typed}\n".encode())
        return started, until(r"GOT:(.*?)\r?\n")[1]
    finally:
        child.kill()
        child.wait()
        os.close(ours)


@pytest.mark.parametrize("shell", AT_A_PROMPT)
@pytest.mark.parametrize(
    ("typed", "given"),
    [
        ("onex mod\t", "[models]"),
        ("onex comp\tzs\t", "[completion][zsh]"),
        ("onex models li\t", "[models][list]"),
        ("onex models add openr\t", "[models][add][openrouter]"),
        ("onex models only lo\t", "[models][only][local]"),
        ("onex -v doct\t", "[-v][doctor]"),
        ("onex delegate 'a task' --js\t", "[delegate][a task][--json]"),
        ("onex delegate --prompt-fi\tno\t", "[delegate][--prompt-file][notes.txt]"),
        ("onex models add gemini openr\t", "[models][add][gemini][openr]"),
    ],
    ids=lambda value: value.replace("\t", "_") if "\t" in value else "",
)
def test_ac225_a_person_presses_tab(
    shell: str, typed: str, given: str, tmp_path: Path
) -> None:
    """T2, T3, T4, T5. The last one: a second provider cannot stand there."""
    started, got = _after_tab(shell, typed, tmp_path, _script(shell))
    assert got == given
    assert not re.search("not found|error|insecure|no such", started, re.IGNORECASE)


ODD = """Don't use `touch hit` or $(touch hit), "$HOME" or \\ and [x]: 100% odd."""


@pytest.mark.parametrize("shell", AT_A_PROMPT)
def test_ac225_a_sentence_with_odd_letters_stays_a_sentence(
    shell: str, tmp_path: Path
) -> None:
    """T6."""
    odd = click.Command("doctor", help=ODD, params=[click.Option(["--all"], help=ODD)])
    group = click.Group("onex", commands={"doctor": odd})
    text = script(shell, group)
    _, got = _after_tab(shell, "onex doct\t --al\t", tmp_path, text)
    assert got == "[doctor][--all]"
    assert not (tmp_path / "hit").exists()


# -- the command itself ---------------------------------------------------------


@pytest.mark.parametrize("typed", [[], ["tcsh"], ["zsh", "bash"]], ids=len)
def test_ac225_a_wrong_line_prints_nothing_into_the_file(typed: list[str]) -> None:
    """T7."""
    done = CliRunner().invoke(_group(), ["completion", *typed])
    assert done.exit_code == 2
    assert done.stdout == ""
    assert "zsh" in done.stderr


@pytest.mark.parametrize("shell", [*SHELLS, "fish"])
def test_ac225_the_command_prints_the_script(shell: str) -> None:
    """T9, and how to set it up stands at its top, as on the help page."""
    done = CliRunner().invoke(_group(), ["completion", shell])
    assert (done.exit_code, done.stderr) == (0, "")
    assert done.stdout == _script(shell)
    assert os.environ["HOME"] not in done.stdout
    page = CliRunner().invoke(_group(), ["completion", "--help"]).stdout
    lines = [one for one in page.splitlines() if f"onex completion {shell} >" in one]
    assert len(lines) == 1
    assert lines[0].strip() in done.stdout


def test_ac225_a_person_finds_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """T8."""
    page = help_page(["--help", "--all"], _group())
    assert page is not None
    assert completion_command.help
    more = page.partition("More commands:")[2].partition("Options:")[0]
    assert re.search(r"^  completion +\S", more, re.MULTILINE)
    handed: list[list[str]] = []
    monkeypatch.setattr(launcher, "_gate_applies", lambda: True)
    monkeypatch.setattr(launcher, "_signed_in", lambda: False)
    monkeypatch.setattr(launcher, "_api_key_signs_in", lambda: False)
    monkeypatch.setattr(launcher, "hand_over", lambda args: handed.append(list(args)))
    launcher.main(["completion", "zsh"])
    assert handed == [["completion", "zsh"]]
