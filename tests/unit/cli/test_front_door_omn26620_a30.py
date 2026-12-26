# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""onex's front door: a task in quotes, typos and help (OMN-26620 AC193, AC194).

Every case runs the customer's launcher, the function the ``onex`` script calls.

Failure modes, listed before the code:

D1  a task in quotes is refused as an unknown command, or loses the options around it
D2  a single unknown word is sent to a model
D3  a typo gets no suggestion, or one that names a command the person cannot see
D4  a script's mistyped command does not exit 2, or prints on standard output
D5  a task that starts with a dash is read as an option
D6  a command typed in quotes ("models list") is sent to a model
D7  a task that starts with a command's name ("update the readme") runs that command
D8  shell completion gets a help page instead of its words
D9  a signed-out person gets past the sign-in check by typing a task
D10 ``onex help <command>`` ignores the command
D11 the short page names a command that does not exist, or does not say where the rest is
D12 a command of today's page is missing from the full list
D13 ``--all`` is taken from another command's line
D14 bare onex in a script prints another page than ``--help``
D15 the operator switch no longer lists the developer commands
D16 ``onex models`` alone fails, or shows something other than ``onex models list``
D17 words typed without quotes are sent to a model, or nothing says how to send them
"""

from __future__ import annotations

import importlib
import os
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import click
import pytest

import omnimarket

pytestmark = pytest.mark.unit

LAUNCHER = "omnimarket.nodes.node_onex_sign_in_effect.launcher"
SIGN_IN_LINE = "Sign in first: run onex login."
SWITCH = "ONEX_CLI_SHOW_ALL_COMMANDS"


def _launcher() -> ModuleType:
    return importlib.import_module(LAUNCHER)


def _group() -> click.Group:
    from omnibase_core.cli.cli_commands import cli

    return cli


@pytest.fixture(autouse=True)
def _own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("ONEX_ENV", "ONEX_ENVIRONMENTS_FILE", SWITCH, "_ONEX_COMPLETE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def handed(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """What omnibase_core's cli is given to run; it runs nothing here."""
    calls: list[list[str]] = []
    monkeypatch.setattr(_launcher(), "hand_over", lambda args: calls.append(list(args)))
    return calls


def _run(typed: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    """The exit code, standard output and standard error of ``onex <typed>``."""
    code = 0
    try:
        _launcher().main(list(typed))
    except SystemExit as stop:
        code = stop.code if isinstance(stop.code, int) else int(stop.code is not None)
    seen = capsys.readouterr()
    return code, seen.out, seen.err


def _onex(*typed: str, home: Path, **env: str) -> subprocess.CompletedProcess[str]:
    """The same, as a program of its own."""
    program = f"import sys; from {LAUNCHER} import main; main(sys.argv[1:])"
    here = str(Path(omnimarket.__file__).parents[1])  # the code under test
    return subprocess.run(
        [sys.executable, "-c", program, *typed],
        capture_output=True,
        text=True,
        check=False,
        timeout=240,
        stdin=subprocess.DEVNULL,
        env={"HOME": str(home), "PATH": "/usr/bin:/bin", "PYTHONPATH": here, **env},
    )


# -- AC193: a task in quotes ---------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "task", "as_json"),
    [
        (["explain app.py"], "explain app.py", False),
        (["explain app.py", "--json"], "explain app.py", True),
        (["--verbose", "explain app.py"], "explain app.py", False),
        (["- fix the list"], "- fix the list", False),
        (["--why does this fail?", "--json"], "--why does this fail?", True),
        (["update the readme"], "update the readme", False),
        (["models are slow to load, fix it"], "models are slow to load, fix it", False),
        (["model adds a wrong total"], "model adds a wrong total", False),
        (["fix this\nand that"], "fix this\nand that", False),
    ],
)
def test_ac193_text_in_quotes_runs_as_a_task(
    typed: list[str],
    task: str,
    as_json: bool,
    handed: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """D1, D5, D7. The line is read back with the delegate command's own parser."""
    code, out, err = _run(typed, capsys)
    assert (code, out, err) == (0, "", "")
    assert len(handed) == 1
    line = handed[0]
    assert ("--verbose" in line) == ("--verbose" in typed)
    line = [word for word in line if word != "--verbose"]
    assert line[0] == "delegate"
    delegate = _group().get_command(click.Context(_group()), "delegate")
    assert delegate is not None
    read = delegate.make_context("delegate", line[1:]).params
    assert read["prompt"] == task
    assert read["force_json"] is as_json


@pytest.mark.parametrize("word", ["explain", "foo", "", "   "])
def test_ac193_one_unknown_word_never_runs_as_a_task(word: str, tmp_path: Path) -> None:
    """D2, D4: exit 2, nothing on standard output, and how to send it when it is a task."""
    done = _onex(word, home=tmp_path)
    assert done.returncode == 2
    assert done.stdout == ""
    assert "No such command" in done.stderr
    assert (f"onex delegate {word}" in done.stderr) is bool(word.strip())
    assert not (tmp_path / ".onex_state").exists()


@pytest.mark.parametrize(
    ("typed", "meant"),
    [
        (["delgate"], "delegate"),
        (["delgate", "explain app.py"], "delegate"),
        (["modles", "list"], "models"),
        (["docter", "--json"], "doctor"),
    ],
    ids=" ".join,
)
def test_ac193_a_typo_names_the_command(
    typed: list[str],
    meant: str,
    handed: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """D3, D4."""
    code, out, err = _run(typed, capsys)
    assert code == 2
    assert out == ""
    assert f"Did you mean '{meant}'?" in err
    assert handed == []


@pytest.mark.parametrize("word", ["kafak", "tickett", "legder"])
def test_ac193_a_suggestion_never_names_a_hidden_command(
    word: str, handed: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    """D3: kafka, ticket and ledger are developer commands the help page leaves out."""
    code, out, err = _run([word], capsys)
    assert (code, out, handed) == (2, "", [])
    assert "Did you mean" not in err


def test_ac193_a_hidden_command_still_runs_by_its_name(
    handed: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    """D3: a developer's script that names one is handed over as it is."""
    assert _run(["kafka", "--help"], capsys)[0] == 0
    assert handed == [["kafka", "--help"]]


@pytest.mark.parametrize(
    ("typed", "meant"),
    [
        ("models list", "onex models list"),
        ("modles list", "onex models list"),
        ("models lst", "onex models list"),
        ("modles lst --json", "onex models list --json"),
        ("delegate --json hello", "onex delegate --json hello"),
        ("doctor --json", "onex doctor --json"),
    ],
)
def test_ac193_a_command_in_quotes_is_not_sent_to_a_model(
    typed: str,
    meant: str,
    handed: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """D4, D6: what a script's badly quoted command looks like."""
    code, out, err = _run([typed], capsys)
    assert (code, out, handed) == (2, "", [])
    assert meant in err


def test_ac193_words_without_quotes_say_how_to_send_them(
    handed: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    """D17."""
    code, out, err = _run(["explain", "it's", "app.py", "--json"], capsys)
    assert (code, out, handed) == (2, "", [])
    assert "No such command 'explain'" in err
    import shlex

    shown = err[err.index("onex ", err.index("No such command")) :].splitlines()[0]
    assert shlex.split(shown) == ["onex", "explain it's app.py", "--json"]


def test_ac193_shell_completion_still_gets_its_words(tmp_path: Path) -> None:
    """D8: completion runs onex with no words and its output captured."""
    done = _onex(
        home=tmp_path,
        _ONEX_COMPLETE="bash_complete",
        COMP_WORDS="onex mod",
        COMP_CWORD="1",
    )
    assert done.stdout.split() == ["plain,models"]


def test_ac193_a_task_does_not_pass_the_sign_in_check(
    handed: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """D9: with the contract's sign-in setting on and nobody signed in."""
    monkeypatch.setattr(_launcher(), "_gate_applies", lambda: True)
    monkeypatch.setattr(_launcher(), "_signed_in", lambda: False)
    monkeypatch.setattr(_launcher(), "_api_key_signs_in", lambda: False)
    code, out, err = _run(["explain app.py"], capsys)
    assert (code, out, err.strip(), handed) == (1, "", SIGN_IN_LINE, [])


@pytest.mark.parametrize(
    ("typed", "same_as"),
    [(["help"], ["--help"]), (["help", "--all"], ["--help", "--all"])],
    ids=["help", "help --all"],
)
def test_ac193_onex_help_is_the_help_page(
    typed: list[str], same_as: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    asked = _run(typed, capsys)
    assert asked[0] == 0
    assert "delegate" in asked[1]
    assert asked == _run(same_as, capsys)


@pytest.mark.parametrize(
    "path", [["models"], ["models", "add"], ["doctor"]], ids=" ".join
)
def test_ac193_help_for_one_command(
    path: list[str], handed: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    """D10."""
    assert _run(["help", *path], capsys)[0] == 0
    assert handed == [[*path, "--help"]]


def test_ac193_help_for_a_mistyped_command_is_the_typo_answer(
    handed: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = _run(["help", "delgate"], capsys)
    assert (code, out, handed) == (2, "", [])
    assert "Did you mean 'delegate'?" in err


def test_ac193_onex_models_alone_prints_the_list(tmp_path: Path) -> None:
    """D16."""
    alone, listed = (_onex("models", *more, home=tmp_path) for more in ([], ["list"]))
    assert alone.returncode == listed.returncode == 0, alone.stderr
    assert "Google Gemini" in listed.stdout
    assert alone.stdout.startswith(listed.stdout)
    assert "onex models add" in alone.stdout[len(listed.stdout) :]


# -- AC194: everyday commands first, the rest with --all -----------------------


def _sections(page: str) -> dict[str, list[str]]:
    """The names each section of a help page lists, in order."""
    found: dict[str, list[str]] = {}
    title = ""
    for line in page.splitlines():
        if re.fullmatch(r"\S.*:", line):
            title = line[:-1]
            found[title] = []
        elif title and (row := re.match(r"  ([a-z][a-z-]*)(?:\s{2,}|$)", line)):
            found[title].append(row.group(1))
    return found


def _todays_page() -> list[str]:
    """Every command omnibase_core's own help page lists for this person."""
    page = _group().get_help(click.Context(_group(), info_name="onex"))
    listed = _sections(page)
    return sorted(listed["Commands"] + listed.get("Developer commands", []))


def test_ac194_help_shows_the_everyday_commands_and_names_the_rest(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """D11."""
    code, page, err = _run(["--help"], capsys)
    assert (code, err) == (0, "")
    listed = _sections(page)
    everyday = listed["Everyday commands"]
    assert everyday[:2] == ["delegate", "models"]
    assert {"doctor", "login", "settings", "update"} <= set(everyday)
    assert set(everyday) < set(_todays_page())
    assert sum(everyday == names for names in listed.values()) == 1
    others = [name for name in _todays_page() if name not in everyday]
    assert not [n for n in others if any(n in names for names in listed.values())]
    assert "onex --help --all" in page
    assert 'onex "' in page  # how to send a task, the first thing a person wants
    assert len(page.splitlines()) <= 40


def test_ac194_the_everyday_commands_stand_before_the_others(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """D11, D12."""
    for typed in (["--help"], ["--help", "--all"]):
        listed = _sections(_run(typed, capsys)[1])
        titles = [title for title in listed if "ommands" in title]
        assert titles[0] == "Everyday commands", titles
    assert "More commands" in titles


def test_ac194_all_lists_every_command_of_todays_page(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """D12."""
    everyday = _sections(_run(["--help"], capsys)[1])["Everyday commands"]
    for typed in (["--help", "--all"], ["--all", "--help"]):
        code, page, err = _run(typed, capsys)
        assert (code, err) == (0, ""), typed
        listed = _sections(page)
        assert listed["Everyday commands"] == everyday
        # Amended 2026-12-24: core's own page does not know AC225's command yet.
        assert sorted(everyday + listed["More commands"]) == sorted(
            [*_todays_page(), "completion"]
        )


def test_ac194_all_belongs_to_the_command_that_has_it(
    handed: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    """D13."""
    for typed in (["uninstall", "--all"], ["uninstall", "--help", "--all"]):
        assert _run(typed, capsys)[0] == 0
    assert handed == [["uninstall", "--all"], ["uninstall", "--help", "--all"]]


def test_ac194_bare_onex_in_a_script_prints_the_same_page(tmp_path: Path) -> None:
    """D14: and in a terminal it opens the onex TUI, which core does."""
    alone, asked = _onex(home=tmp_path), _onex("--help", home=tmp_path)
    assert alone.returncode == asked.returncode == 0
    assert "Everyday commands" in alone.stdout
    assert alone.stdout == asked.stdout


def test_ac194_bare_onex_in_a_terminal_is_handed_over(
    handed: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """D14."""
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    assert _run([], capsys) == (0, "", "")
    assert handed == [[]]


def test_ac194_the_operator_switch_still_lists_every_command(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D15."""
    monkeypatch.setitem(os.environ, SWITCH, "1")
    listed = _sections(_run(["--help"], capsys)[1])
    assert "kafka" in listed["Developer commands"]
    names = [name for title in listed if "commands" in title for name in listed[title]]
    assert sorted(names) == _todays_page()
