# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The help page of ``onex models`` (OMN-26620 AC224).

It listed nineteen commands side by side, most of them for a developer, and cut each
sentence: "Store PROVIDER's key, then test it with one...".

Failure modes, listed before the code:

H1  a command of the page before is on neither list, so nobody finds it any more
H2  a sentence is cut, or runs over the edge of a window of 80 columns
H3  an example names a command or an option that does not exist
H4  ``--all`` is refused, or changes what another command does
H5  ``onex models`` alone no longer prints the list of models
H6  with the sign-in setting on, a signed-out person cannot read the page
H7  Tab's list says something else about a command than the page
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterator

import click
import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_model_setup_effect.cli_model_group import models_group
from omnimarket.nodes.node_onex_sign_in_effect.launcher import resolve

pytestmark = pytest.mark.unit

EVERYDAY = ["list", "add", "test", "first", "only", "reorder", "remove"]


@pytest.fixture(autouse=True)
def _own_home(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("HOME", str(tmp_path_factory.mktemp("home")))
        patch.delenv("ONEX_CLI_SHOW_ALL_COMMANDS", raising=False)
        yield


def _page(*words: str) -> str:
    root = click.Group("onex", commands={"models": models_group})
    done = CliRunner().invoke(
        root, ["models", *words], prog_name="onex", terminal_width=80
    )
    assert done.exit_code == 0, done.output
    return done.output


def _rows(page: str) -> dict[str, str]:
    """Each command of the page, with its whole sentence."""
    found: dict[str, str] = {}
    name = ""
    for line in page.partition("Options:")[0].splitlines():
        if row := re.match(r"  ([a-z][a-z-]*) {2,}(\S.*)", line):
            name = row[1]
            found[name] = row[2]
        elif name and re.match(r" {6,}\S", line):
            found[name] += " " + line.strip()
        else:
            name = ""
    return found


def _listed_before() -> set[str]:
    """What click itself lists for the group: the page before this one."""
    ctx = click.Context(models_group, info_name="onex models")
    commands = (models_group.get_command(ctx, name) for name in models_group.commands)
    return {one.name for one in commands if one and one.name and not one.hidden}


def test_ac224_the_page_shows_the_everyday_commands_in_whole_sentences() -> None:
    """H2."""
    page = _page("--help")
    rows = _rows(page)
    assert list(rows) == EVERYDAY
    assert all(re.fullmatch(r"[A-Z].*\.", said) for said in rows.values()), rows
    assert "..." not in page.partition("Usage:")[2].partition("\n")[2]
    assert max(map(len, page.splitlines())) <= 80
    assert "onex models --help --all" in page


@pytest.mark.parametrize("words", [["--help", "--all"], ["--all", "--help"]])
def test_ac224_every_command_is_on_the_whole_page(words: list[str]) -> None:
    """H1, H2, H4."""
    page = _page(*words)
    rows = _rows(page)
    assert _listed_before() > set(EVERYDAY), "the positive control"
    assert set(rows) == _listed_before()
    assert list(rows)[: len(EVERYDAY)] == EVERYDAY
    assert all(said.endswith(".") and "..." not in said for said in rows.values()), rows
    assert max(map(len, page.splitlines())) <= 80


def test_ac224_the_commands_of_the_page_before_are_all_there() -> None:
    """H1: the test above asks the group itself, which knows nothing of a lost command."""
    before = (
        "add add-model connect connections default-model discover first list only overlay "
        "refresh-connection refresh-prices remove remove-connection reorder review-gateway "
        "review-gateway-key-probe select-connection test test-connection"
    )
    assert set(before.split()) <= set(_rows(_page("--help", "--all")))


def test_ac224_every_list_says_the_same_about_a_command() -> None:
    """H7: Tab's list asks each command for its short help."""
    ctx = click.Context(models_group)
    for name, said in _rows(_page("--help")).items():
        command = models_group.get_command(ctx, name)
        assert command is not None
        assert command.get_short_help_str(10_000) == said


def test_ac224_the_examples_are_commands_that_exist() -> None:
    """H3: each is read by the parser of its own command."""
    page = _page("--help")
    examples = re.findall(r"^  (onex models \S.*?)(?: {2,}|$)", page, re.MULTILINE)
    assert len(examples) >= 3, page
    for line in examples:
        name, *rest = shlex.split(line)[2:]
        command = models_group.get_command(click.Context(models_group), name)
        assert command is not None, line
        command.make_context(name, rest)


def test_ac224_all_belongs_to_the_page_alone() -> None:
    """H4: a command that has no such option still says so; alone it is explained."""
    done = CliRunner().invoke(models_group, ["list", "--all"])
    assert done.exit_code == 2
    assert "No such option" in done.output
    alone = CliRunner().invoke(models_group, ["--all"])
    assert alone.exit_code == 2
    assert "onex models --help --all" in alone.output


def test_ac224_the_list_still_comes_without_a_command() -> None:
    """H5."""
    alone = _page()
    assert "Google Gemini" in alone
    assert "Everyday commands" not in alone


@pytest.mark.parametrize("words", [["--help"], ["--help", "--all"]])
def test_ac224_a_signed_out_person_can_read_the_page(words: list[str]) -> None:
    """H6: the launcher sees that help is asked for."""
    root = click.Group("onex", commands={"models": models_group})
    assert resolve(["models", *words], root) == (("models",), True)
