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

from omnimarket.handlers import tool_environment_swap
from omnimarket.nodes.node_onex_installer_render_compute.handlers.handler_onex_installer_render import (
    HandlerOnexInstallerRender,
)
from omnimarket.nodes.node_onex_installer_render_compute.models.model_onex_installer import (
    ModelOnexInstallerRequest,
)
from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
    HandlerOnexUpdate,
    step_of,
)

pytestmark = pytest.mark.unit

_REQUEST = Path(__file__).resolve().parents[3] / "packages/omninode-onex/installer.json"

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
        ["/bin/bash", "-c", f'{script}\nLOG="$1"\nLOG_MARK=2\nuv_step', "-", log],
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert told.stdout == f"{int(100 * share)} {words}\n", told.stderr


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

    if cleaned_by == "onex update":
        HandlerOnexUpdate(tool_env=another_disk.live, home=tmp_path).remove_leftovers()
    else:
        clean = f'{script}\nLOG=/dev/null\nremove_leftovers "$1"'
        subprocess.run(
            ["/bin/bash", "-c", clean, "-", another_disk.live.parent],
            env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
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
