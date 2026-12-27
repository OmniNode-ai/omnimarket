# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the bar of ``onex update`` and of the installer says (OMN-26620 AC228).

Both read the same lines of uv, one in Python and one in the installer's shell script.

Failure modes, listed before the code:
  F4  the bar claims a progress that uv did not report, or never leaves its first step.
  F9  another uv words its lines another way, and the bar names a step that is not true.
  F15 the installer and the command say different things about the same lines.
  F16 the new onex has to be copied, for its folder is on another disk: the disk is full, and
      the old onex is gone already, or its long removal leaves no onex for that time, or half
      a copy stays beside it, or a first onex cannot be installed there at all.
  F18 ctrl+c in the middle of the swap leaves half of it.
  F23 an update is killed while it copies the new onex from another disk, and the copy stays
      beside the installed one for good.
  F24 in the own layer of a container image the old onex has to go before the new one gets its
      place: only a part of it can go, or the last step fails, and no whole onex is left.
"""

from __future__ import annotations

import errno
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers import tool_environment_swap
from omnimarket.handlers.load_in_words import arrived, size_of, time_left
from omnimarket.models.onex_update import ModelOnexUpdateStep
from omnimarket.nodes.node_onex_installer_render_compute.handlers.handler_onex_installer_render import (
    HandlerOnexInstallerRender,
)
from omnimarket.nodes.node_onex_installer_render_compute.models.model_onex_installer import (
    ModelOnexInstallerRequest,
)
from omnimarket.nodes.node_onex_update_effect.handlers import handler_onex_update
from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
    HandlerOnexUpdate,
    step_of,
)

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[3]
_REQUEST = _ROOT / "packages/omninode-onex/installer.json"

#: As uv 0.13.8 and 0.14.0 write them without a terminal; files under a megabyte have no line.
_PYTHON = "Downloading cpython-3.12.13-macos-aarch64-none (download) (16.0MiB)\n"
_PYTHON_THERE = " Downloaded cpython-3.12.13-macos-aarch64-none (download)\n"
_LIST = "Resolved 119 packages in 7m 01s\n"
_LARGE = "Downloading lxml (8.0MiB)\nDownloading grpcio (1.0GiB)\n"
_ONE = " Downloaded lxml\n"
_BOTH = _ONE + " Downloaded grpcio\n"

_STEPS = [
    ("", 0, "Reading the package list"),
    (_PYTHON, 0, "Downloading, 0 of 1 large files"),
    (_PYTHON + _PYTHON_THERE, 0, "Reading the package list"),
    (_LIST, 0, "Downloading"),
    (_LIST + _LARGE, 0, "Downloading, 0 of 2 large files"),
    (_LIST + _LARGE + _ONE, 8 / 1032, "Downloading, 1 of 2 large files"),
    (_PYTHON + _PYTHON_THERE + _LIST + _LARGE, 16 / 1048, "Downloading, 1 of 3"),
    (_LIST + _LARGE + _BOTH, 1, "Downloading, 2 of 2 large files"),
    (_LIST + _LARGE + _BOTH + "Prepared 119 packages in 9m\n", 1, "Installing"),
    ("Something that no uv says today\n", 0, "Installing"),
]


@pytest.fixture(scope="module")
def script() -> str:
    """The installer without its last line, which runs it."""
    request = ModelOnexInstallerRequest.model_validate_json(_REQUEST.read_text())
    text = HandlerOnexInstallerRender().handle(request).script
    functions, called, rest = text.rpartition('\nmain "$@"')
    assert called
    assert not rest.strip()
    return functions


@pytest.mark.parametrize(("said", "share", "step"), _STEPS)
def test_ac228_command_and_installer_name_the_step_that_uv_reports(
    script: str, tmp_path: Path, said: str, share: float, step: str
) -> None:
    percent, words = step_of(said)
    assert words.startswith(step)
    if not words.startswith(("Reading", "Installing")):
        assert percent == 10 + int(75 * share)

    log = tmp_path / "install.log"
    log.write_text("Running: uv\n" + said)
    told = subprocess.run(
        ["/bin/bash", "-s", "--", log],
        input=f'{script}\nLOG="$1"\nLOG_MARK=2\nuv_step',
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert told.stdout == f"{int(100 * share)} {words}\n", told.stderr


def _said_by(script: str, *line: str) -> str:
    """What a function of the installer puts into the variable said."""
    return subprocess.run(
        ["/bin/bash", "-s", "--", *line],
        input=f'{script}\nset_"$1" said "${{@:2}}"\nprintf %s "$said"',
        env={"HOME": "/nonexistent", "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    ).stdout


@pytest.mark.parametrize(
    ("size", "words"),
    [
        (400, "1 KB"),
        (31_900, "32 KB"),
        (100_000, "0.1 MB"),
        (1_960_000, "2.0 MB"),
        (9_999_999, "10.0 MB"),
        (33_400_000, "33 MB"),
        (1_260_000_000, "1.3 GB"),
    ],
)
def test_ac231_command_and_installer_write_the_same_sizes(
    script: str, size: int, words: str
) -> None:
    """F15."""
    assert size_of(size) == words
    assert _said_by(script, "mb", str(size)) == words


@pytest.mark.parametrize(
    ("there", "everything", "words"),
    [
        (0, 33_400_000, "0 of 33 MB"),
        (21_400_000, 33_400_000, "21 of 33 MB"),
        (33_400_000, 33_400_000, "33 of 33 MB"),
        (33_600_000, 33_600_000, "34 of 34 MB"),
        (52_000, 1_960_000, "0.1 of 2.0 MB"),
        (1_960_000, 1_960_000, "2.0 of 2.0 MB"),
        (12_000, 31_900, "12 of 32 KB"),
        (840_000_000, 1_260_000_000, "0.8 of 1.3 GB"),
    ],
)
def test_ac231_command_and_installer_count_the_same_way(
    script: str, there: int, everything: int, words: str
) -> None:
    """F15: the last number is the whole."""
    step = ModelOnexUpdateStep(
        percent=1, doing="", seconds=0, there=there, everything=everything
    )
    assert arrived(step) == words
    assert _said_by(script, "of_total", str(there), str(everything)) == words


@pytest.mark.parametrize(
    ("seconds", "words"),
    [
        (0, "1 second left"),
        (3, "3 seconds left"),
        (59, "59 seconds left"),
        (60, "about 1 minute left"),
        (100, "about 2 minutes left"),
        (1140, "about 19 minutes left"),
    ],
)
def test_ac231_command_and_installer_say_the_same_time(
    script: str, seconds: int, words: str
) -> None:
    """F15."""
    assert time_left(seconds) == words
    assert _said_by(script, "time_left", str(seconds)) == words


def test_ac228_a_wait_is_explained_after_a_minute(script: str) -> None:
    """F15: the tests of the wait itself make it a second, so they cannot see this number."""
    told = subprocess.run(
        ["/bin/bash", "-s"],
        input=f'{script}\necho "$LONG_SECONDS"',
        env={"HOME": "/nonexistent", "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert (handler_onex_update._LONG_SECONDS, told.strip()) == (60, "60")


def test_ac231_command_window_and_installer_judge_by_the_same_numbers(
    script: str,
) -> None:
    """F15: one says that the connection is slow, or a time, where the others do not."""
    nodes = _ROOT / "src/omnimarket/nodes"
    update, window = (
        yaml.safe_load((nodes / name / "contract.yaml").read_text())[bounds]
        for name, bounds in (
            ("node_onex_update_effect", "update_bounds"),
            ("node_onex_setup_effect", "tui_bounds"),
        )
    )
    told = subprocess.run(
        ["/bin/bash", "-s"],
        input=f'{script}\necho "$SPEED_OVER $SPEED_AFTER $FINISH_SECONDS $SLOW_SPEED"',
        env={"HOME": "/nonexistent", "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert [int(number) for number in told.split()] == [
        update["speed_over_seconds"],
        update["speed_after_seconds"],
        update["finish_seconds"],
        window["update_slow_bytes_a_second"],
    ]


class _AnotherDisk:
    """An installed onex and a prepared one whose folders cannot be exchanged."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.live = root / "tools/omninode-onex"
        self.new = root / "aside/omninode-onex"
        self.launcher = root / "bin/onex"
        for place, version in ((self.live, "old"), (self.new, "new")):
            (place / "bin").mkdir(parents=True)
            (place / "bin/onex").write_text(version)
            (place / "uv-receipt.toml").write_text(
                f'[tool]\nentrypoints = [{{ name = "onex", install-path = "{place}" }}]\n'
            )

        self.image_layer = False  # a container image's own folders cannot be renamed
        self.broken = False  # nothing can get the place of the installed one any more
        exchange, rename = tool_environment_swap.exchange_paths, Path.rename

        def refuse(first: Path, second: Path) -> None:
            if self.image_layer or first.parent != second.parent:
                raise OSError(errno.EXDEV, "Invalid cross-device link")

        def exchanged(first: Path, second: Path) -> None:
            refuse(first, second)
            exchange(first, second)

        def renamed(first: Path, second: Path) -> Path:
            if self.broken and second == self.live:
                raise OSError(errno.EIO, "Input/output error")
            if self.new in (first, *first.parents) or first == self.live:
                refuse(first, second)
            return rename(first, second)

        monkeypatch.setattr(tool_environment_swap, "exchange_paths", exchanged)
        monkeypatch.setattr(Path, "rename", renamed)

    def beside(self) -> list[str]:
        return sorted(path.name for path in self.live.parent.iterdir())

    def put_in_place(self) -> None:
        tool_environment_swap.put_in_place(self.new, self.live, self.launcher.parent)


@pytest.fixture
def another_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _AnotherDisk:
    return _AnotherDisk(tmp_path, monkeypatch)


@pytest.mark.parametrize("image_layer", [False, True])
def test_ac228_an_onex_on_another_disk_is_copied_before_the_old_one_goes(
    another_disk: _AnotherDisk, monkeypatch: pytest.MonkeyPatch, image_layer: bool
) -> None:
    answers: list[str] = []
    remove = shutil.rmtree

    def watched(path: Path, **more: bool) -> None:
        if another_disk.live.exists():
            answers.append((another_disk.live / "bin/onex").read_text())
        remove(path, **more)

    monkeypatch.setattr(shutil, "rmtree", watched)
    another_disk.image_layer = image_layer
    another_disk.put_in_place()
    assert another_disk.launcher.read_text() == "new"
    assert another_disk.beside() == ["omninode-onex"]
    if not image_layer:  # nothing is removed while no onex is there
        assert answers[-1] == "new"


def test_ac228_a_first_onex_can_be_installed_on_another_disk(
    another_disk: _AnotherDisk,
) -> None:
    shutil.rmtree(another_disk.live.parent)
    another_disk.put_in_place()
    assert another_disk.launcher.read_text() == "new"
    assert another_disk.beside() == ["omninode-onex"]


def test_ac228_a_full_disk_leaves_the_old_onex_and_no_half_copy(
    another_disk: _AnotherDisk, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_room(_source: Path, target: Path, **_more: object) -> None:
        target.mkdir()
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(shutil, "copytree", no_room)
    with pytest.raises(OSError, match="No space"):
        another_disk.put_in_place()
    assert another_disk.launcher.exists() is False
    assert (another_disk.live / "bin/onex").read_text() == "old"
    assert another_disk.beside() == ["omninode-onex"]


#: The last step of an update on another disk, killed after the first folder is copied.
_KILLED_IN_THE_COPY = """
import os, shutil, signal, sys
from pathlib import Path
from omnimarket.handlers import tool_environment_swap

def another_disk(first, second):
    raise OSError(18, "Invalid cross-device link")

def killed(source, target, *more, copy=shutil.copytree, **named):
    copy(source, target, *more, **named)
    os.kill(os.getpid(), signal.SIGKILL)

tool_environment_swap.exchange_paths = another_disk
shutil.copytree = killed
tool_environment_swap.put_in_place(*map(Path, sys.argv[1:]))
"""


@pytest.mark.parametrize("cleaned_by", ["onex update", "the install line"])
def test_ac228_a_copy_that_a_killed_update_left_goes_with_the_next_one(
    another_disk: _AnotherDisk, script: str, tmp_path: Path, cleaned_by: str
) -> None:
    """F23."""
    places = [another_disk.new, another_disk.live, another_disk.launcher.parent]
    killed = subprocess.Popen([sys.executable, "-c", _KILLED_IN_THE_COPY, *places])
    assert killed.wait() == -signal.SIGKILL
    [copy] = [name for name in another_disk.beside() if name != "omninode-onex"]
    # The same of an update that still runs: its number belongs to a program that is there.
    running = copy.replace(str(killed.pid), str(os.getppid()))
    assert running != copy, "nobody can tell whose copy it is"
    (another_disk.live.parent / running).mkdir()
    # The old onex of an update that ended, when the computer was turned off right after it.
    (another_disk.live.parent / copy.replace(".new", ".old")).mkdir()

    if cleaned_by == "onex update":
        HandlerOnexUpdate(tool_env=another_disk.live, home=tmp_path).remove_leftovers()
    else:
        subprocess.run(
            ["/bin/bash", "-s", "--", another_disk.live.parent],
            input=f'{script}\nLOG=/dev/null\nremove_leftovers "$1"',
            env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
            text=True,
            check=True,
        )
    assert another_disk.beside() == sorted(["omninode-onex", running])


@pytest.mark.skipif(os.geteuid() == 0, reason="root can remove everything")
def test_ac228_an_onex_that_cannot_go_wholly_stays_whole(
    another_disk: _AnotherDisk,
) -> None:
    """F24."""
    another_disk.image_layer = True
    others = another_disk.live / "lib/python3.12"
    others.mkdir(parents=True)
    (others / "module.py").write_text("old")
    others.chmod(0o555)
    try:
        with pytest.raises(OSError, match="cross-device"):
            another_disk.put_in_place()
    finally:
        others.chmod(0o755)
    assert (another_disk.live / "bin/onex").read_text() == "old"
    assert (others / "module.py").read_text() == "old"
    assert another_disk.beside() == ["omninode-onex"]


def test_ac228_the_only_whole_onex_is_never_removed(another_disk: _AnotherDisk) -> None:
    """F24."""
    another_disk.image_layer = another_disk.broken = True
    with pytest.raises(OSError, match="Input/output"):
        another_disk.put_in_place()
    whole = another_disk.live.parent.glob("*/bin/onex")
    assert [onex.read_text() for onex in whole] == ["new"]


def test_ac228_ctrl_c_in_the_middle_of_the_swap_waits_for_its_end(
    another_disk: _AnotherDisk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F18."""
    copy = shutil.copytree

    def copy_and_press(source: Path, target: Path, *more: Any, **named: Any) -> None:
        copy(source, target, *more, **named)
        if str(target).endswith(".new"):  # it calls itself for every folder
            os.kill(os.getpid(), signal.SIGINT)

    monkeypatch.setattr(shutil, "copytree", copy_and_press)
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        with pytest.raises(KeyboardInterrupt):
            another_disk.put_in_place()
    finally:
        signal.signal(signal.SIGINT, before)
    assert another_disk.launcher.read_text() == "new"
