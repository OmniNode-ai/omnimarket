# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The files ``@`` offers in the onex TUI, and what of them goes to a model (OMN-26620 AC202).

Failure modes, listed before the code:

P1  a secret file is offered or sent, by its own name, by its folder, or through a link
    with a harmless name (OMN-28180)
P2  a file outside the project is offered or sent, through a link or with ``..``
P3  the files of the home folder are offered, or a task that names one there goes without
    it and nobody knows
P4  a very large folder is read to its end before anything is shown
P5  what git ignores, such as installed packages, fills the list
P6  a folder that git does not know offers nothing, or git is asked although nothing says
    it is there: on a Mac without it that opens an install window
P7  a file that was deleted, a folder or a submodule is offered
P8  a name with a space, a line break or other letters is cut
P9  an address or a decorator is taken for a file, or a file that was typed by hand is not
P10 a file that cannot go along is left out and nobody knows
P11 the file a person means stands far down the list, or a chosen name is taken for
    the beginning of a longer one
P12 a file's name holds a line break or a code that drives the terminal
P13 two links that point at each other end the onex TUI: Python before 3.13 has an error
    of its own for them
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.handlers.task_context import ChosenFile
from omnimarket.nodes.node_onex_setup_effect.handlers import project_files
from omnimarket.nodes.node_onex_setup_effect.handlers.project_files import (
    files_of,
    files_offered,
    names_here,
    typed_name,
)

__all__ = ["pytestmark"]

pytestmark = pytest.mark.unit

MANY = 1000
KEY = "a made-up word: quokkaberry"
SECRETS = (".env", "deploy/server.pem", ".aws/config", "keys/id_rsa")
PLAIN = ("README.md", "src/app.py", "src/my notes é.txt")


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr("pwd.getpwuid", lambda _: _Account(str(home)))
    return home


class _Account:
    def __init__(self, folder: str) -> None:
        self.pw_dir = folder


def _git(folder: Path, *words: str) -> None:
    subprocess.run(
        ["git", *words],
        cwd=folder,
        env=scrub_git_location_env(os.environ),
        check=True,
    )


@pytest.fixture(params=["git", "no git"])
def project(
    request: pytest.FixtureRequest, home: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """A project with plain and secret files, links, and things nobody chooses."""
    root = home / "project"
    outside = home / "letters.txt"
    outside.write_text(KEY)
    for name in (*SECRETS, *PLAIN):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(KEY if name in SECRETS else f"text of {name}")
    (root / "settings.txt").symlink_to(root / ".env")
    (root / "letters.txt").symlink_to(outside)
    (root / "friends").symlink_to(home)
    (root / "node_modules/left-pad").mkdir(parents=True)
    (root / "node_modules/left-pad/index.js").write_text("x")
    if request.param == "git":
        (root / ".gitignore").write_text("node_modules\n")
        (root / "gone.py").write_text("x")
        _git(root, "init", "-q")
        _git(root, "add", "-A")
        (root / "gone.py").unlink()
    monkeypatch.chdir(root)
    return root


def test_ac202_plain_files_are_offered_and_nothing_else(project: Path) -> None:
    """P1, P2, P5, P6, P7, P8."""
    offered = files_offered(names_here(MANY), "", MANY)
    assert set(offered) - {".gitignore"} == set(PLAIN)


def test_ac202_the_home_folder_offers_nothing(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P3: and a folder above it offers nothing either."""
    (home / "diary.txt").write_text("x")
    for folder, name in ((home, "diary.txt"), (home.parent, "home/diary.txt")):
        monkeypatch.chdir(folder)
        assert names_here(MANY) == ()
        assert files_offered([name], "", MANY) == []
        assert files_of(f"explain @{name} and @property", ()) == ((), {name: "home"})


def test_ac202_a_very_large_folder_is_not_read_to_its_end(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P4, P6: and git is not started where no folder belongs to it."""
    root = home / "large"
    for number in range(60):
        (root / f"d{number}").mkdir(parents=True)
        (root / f"d{number}/a.py").write_text("x")
    monkeypatch.chdir(root)
    seen: list[str] = []
    real = os.walk

    def walk(top: str | Path) -> object:
        for here in real(top):
            seen.append(here[0])
            yield here

    def no_git(*_: object, **__: object) -> None:
        raise AssertionError("git was started")

    monkeypatch.setattr(project_files.os, "walk", walk)
    monkeypatch.setattr(project_files.subprocess, "run", no_git)
    assert len(names_here(10)) == 10
    assert len(seen) < 20


@pytest.mark.parametrize(
    "task",
    [
        "explain @src/app.py",
        "is @src/app.py, right?",
        "@src/app.py what is it",
        "(see @src/app.py)",
        "what is @src/app.py's size",
        "what is @src/app.py\u2019s size?",
        "run `@src/app.py` for me",
    ],
)
def test_ac202_a_file_named_in_the_task_goes_along(project: Path, task: str) -> None:
    """P9: typed by hand or chosen."""
    text = "text of src/app.py"
    assert files_of(task, ()) == ((ChosenFile("src/app.py", text),), {})


def test_ac202_a_chosen_name_with_a_space_goes_along(project: Path) -> None:
    """P8: and one that was taken out of the task again does not."""
    name = PLAIN[2]
    files, refused = files_of(f"explain @{name} please", (name, "README.md"))
    assert files == (ChosenFile(name, f"text of {name}"),)
    assert not refused


@pytest.mark.parametrize(
    "task",
    [
        "write to sam@example.test",
        "what does @property do",
        "what is in @src",
        "@",
        "@@",
        "say hello",
    ],
)
def test_ac202_what_is_no_file_is_only_text(project: Path, task: str) -> None:
    """P9."""
    assert files_of(task, ()) == ((), {})


@pytest.mark.parametrize(
    ("name", "why"),
    [
        *((name, "secret") for name in SECRETS),
        ("settings.txt", "secret"),
        ("letters.txt", "outside"),
        ("../letters.txt", "outside"),
        ("~/letters.txt", "outside"),
        ("photo.png", "unreadable"),
        ("long.txt", "large"),
    ],
)
def test_ac202_a_file_that_cannot_go_is_named_with_the_reason(
    project: Path, name: str, why: str
) -> None:
    """P1, P2, P10: also when its name was typed by hand."""
    (project / "photo.png").write_bytes(b"\x89PNG\x00\x00")
    (project / "long.txt").write_text("x" * 300_000)
    assert files_of(f"explain @{name}", ()) == ((), {name: why})


def test_ac202_links_in_a_circle_are_no_files(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P13: said as Python 3.12 says it, on every Python."""
    circle = ("one.txt", "two.txt")
    (project / circle[0]).symlink_to(project / circle[1])
    (project / circle[1]).symlink_to(project / circle[0])
    real = Path.resolve

    def resolve(path: Path, strict: bool = False) -> Path:
        if path.name in circle:
            raise RuntimeError(f"Symlink loop from {str(path)!r}")
        return real(path, strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    assert set(circle) <= set(names_here(MANY))
    assert not set(circle) & set(files_offered(names_here(MANY), "", MANY))
    assert files_of("explain @one.txt", ()) == ((), {"one.txt": "unreadable"})


def test_ac202_the_file_a_person_means_comes_first(project: Path) -> None:
    """P11."""
    for name in ("application.md", "src/tapp.py", "zoo/apply.py"):
        (project / name).parent.mkdir(exist_ok=True)
        (project / name).write_text("x")
    offered = files_offered(names_here(MANY), "App", 4)
    assert set(offered[:3]) == {"application.md", "src/app.py", "zoo/apply.py"}
    assert offered[3:] == ["src/tapp.py"]
    assert files_offered(names_here(MANY), "src/a", MANY) == ["src/app.py"]


@pytest.mark.parametrize(
    "name", ["two\nlines.txt", "red\x1b[31m.txt", "turn\u202e.txt"]
)
def test_ac202_a_name_that_writes_to_the_screen_is_not_offered(
    project: Path, name: str
) -> None:
    """P12."""
    (project / name).write_text("x")
    assert name in names_here(MANY)
    assert name not in files_offered(names_here(MANY), "", MANY)


def test_ac202_a_chosen_name_is_not_the_beginning_of_another(project: Path) -> None:
    """P11: and the files go in the order the task names them."""
    (project / "src/app.pyi").write_text("stub")
    (project / "src/app").write_text("no ending")
    chosen = ("src/app.py", "src/app", "README.md")
    files, refused = files_of("is @src/app.pyi right for @README.md?", chosen)
    assert [file.path for file in files] == ["src/app.pyi", "README.md"]
    assert not refused


@pytest.mark.parametrize(
    ("before", "typed"),
    [
        ("explain @", ""),
        ("@src/a", "src/a"),
        ("is (@app", "app"),
        ("explain @src/app.py ", None),
        ("write to sam@app", None),
        ("explain", None),
    ],
)
def test_ac202_only_the_name_at_the_cursor_is_being_typed(
    before: str, typed: str | None
) -> None:
    """P9."""
    assert typed_name(before) == typed


def test_ac202_a_chosen_file_that_is_gone_is_named(project: Path) -> None:
    """P10: it was deleted after it was chosen."""
    assert files_of("explain @was.py", ("was.py",)) == ((), {"was.py": "unreadable"})


def test_the_slow_ports_are_not_loaded(one_import: Callable[[str], set[str]]) -> None:
    """The first ``@`` answers at once: the delegate's ports take seconds to load."""
    loaded = one_import(project_files.__name__)
    assert not [name for name in loaded if "node_delegate_skill_orchestrator" in name]


@pytest.fixture
def one_import() -> Callable[[str], set[str]]:
    import sys

    def run(module: str) -> set[str]:
        code = f"import sys, {module}; print(*sys.modules)"
        done = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, check=True
        )
        return set(done.stdout.split())

    return run
