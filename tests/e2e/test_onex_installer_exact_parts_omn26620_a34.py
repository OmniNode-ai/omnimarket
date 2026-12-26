# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The install line takes exactly the files of onex's list (OMN-26620 AC229 to AC231, AC237).

The rendered installer in a terminal with the real uv, and a package index on this
computer that counts every request and can be slow, lose the connection or spoil a file.

Failure modes, listed before the code:
  E1  uv chooses again: other pages of the index are read, or other files are taken.
  E2  a damaged file is installed, or a list that cannot be read ends in Python's words.
  E3  an update loads parts that are installed already.
  E4  a load that was stopped starts again from the beginning, or the server sends the whole
      file although only the rest was asked for and the file comes out wrong.
  E5  the numbers on the screen claim something that is not so: a time while nothing
      arrives, more megabytes than there are.
  E6  the connection is lost or files are blocked, and the onex that worked is gone.
  E7  where the list cannot be used (none, too old a system, an own index, an added package)
      nothing is installed, or numbers are claimed.
  E8  too little space is seen only when the disk is full.
  E9  two installers at once spoil each other, or one waits for ever.
  E10 the new version does not start, or was withdrawn, and replaces the old one.
  E11 the sentences of the installer and of onex update drift apart.
  E12 the loaded files stay behind after the installation.
  E13 the files of an onex are exchanged while a task runs with them, or the installer
      waits for that task and nobody knows why.
  E14 Tab goes on with the commands of the old onex.
  E15 a repair leaves a damaged file where it is, for the versions are the same.
  E16 the new onex needs long for its first start, and the time stands still meanwhile.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import time
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers import onex_install_program
from omnimarket.handlers.exact_parts import this_system
from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
    PYTHON,
)
from tests.e2e.slow_package_index import PackageIndex
from tests.e2e.test_onex_installer_menu_omn26620_a34 import (
    DOWN,
    ENTER,
    ESC,
    Terminal,
    have,
    installed,
    render,
)
from tests.e2e.test_onex_update_keeps_onex_omn26620_e2e import (
    _PARTS,
    NEW,
    OLD,
    Machine,
    _python,
)
from tests.e2e.test_task_keeps_its_files_omn26620_a34_e2e import (
    other_tools_can_be_installed,
)

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(300)]

_LARGE = 4_000_000
_ONEX = f"omninode_onex-{NEW}-py3-none-any.whl"
_CHANGED = f"omnimarket-{NEW}-py3-none-any.whl"
_SAME = "same_part-1.0-py3-none-any.whl"
_BROKEN = {**_PARTS, "omnibase_core/cli/cli_commands.py": "raise ImportError('no')\n"}


def _row(
    index: PackageIndex, name: str, version: str, unpacked: int = 0
) -> list[object]:
    wheel = index.wheel(name, version)
    content = wheel.read_bytes()
    address = f"{index.url}/files/{wheel.name}"
    digest = hashlib.sha256(content).hexdigest()
    return [name, version, address, len(content), digest, unpacked or 2 * len(content)]


def publish(
    index: PackageIndex,
    version: str,
    *,
    listed: str = "this computer",
    oldest: str = "2.0",
    unpacked: int = 0,
    parts: dict[str, str] = _PARTS,
    text: str = "",
    starts_after: int = 0,
) -> None:
    """A version of onex with a part that changes, one that does not, and one that only
    another system needs."""
    index.add(
        "omnimarket", version, {**parts, "omnimarket/large.bin": os.urandom(_LARGE)}
    )
    does = f"import time\ndef main():\n    time.sleep({starts_after})\n    print('onex {version}')\n"
    files = {"onex_program.py": does}
    if listed:
        index.add("other-part", "1.0", {"other_part.py": ""})
        rows = [
            _row(index, "omnimarket", version, unpacked),
            _row(index, "same-part", "1.0"),
            _row(index, "other-part", "1.0"),
        ]
        here = this_system()[0] if listed == "this computer" else listed
        said = {
            "format": 1,
            "python": PYTHON,
            "news": ["Faster updates"],
            "files": rows,
            "systems": {
                here: {"oldest": oldest, "files": [0, 1]},
                "one-more-system": {"oldest": "2.0", "files": [0, 2]},
            },
        }
        place = f"omninode_onex-{version}.dist-info/extra_metadata/parts.json"
        files[place] = text or json.dumps(said)
    index.add(
        "omninode-onex",
        version,
        files,
        requires=[f"omnimarket=={version}", "same-part==1.0"],
        commands={"onex": "onex_program:main"},
    )


@pytest.fixture
def machine(tmp_path: Path) -> Iterator[Machine]:
    """A computer whose uv has no package index of its own."""
    with PackageIndex(tmp_path / "wheels") as index:
        index.add(
            "same-part", "1.0", {"same_part.py": "", "same.bin": os.urandom(_LARGE)}
        )
        made = Machine(tmp_path, index)
        del made.env["UV_DEFAULT_INDEX"]
        yield made


@pytest.fixture
def terminal(machine: Machine) -> Iterator[Callable[..., Terminal]]:
    started: list[Terminal] = []

    def start(*args: str, **how: Any) -> Terminal:
        started.append(Terminal(machine, *args, **how))
        return started[-1]

    yield start
    for one in started:
        one.close()


def _had(machine: Machine) -> None:
    """The old version is installed, as uv installs it from the index."""
    publish(machine.index, OLD)
    machine.env["UV_DEFAULT_INDEX"] = f"{machine.index.url}/simple"
    have(machine)
    del machine.env["UV_DEFAULT_INDEX"]
    machine.index.asked.clear()
    machine.index.sent.clear()


def _uv_reads_from_here(machine: Machine) -> None:
    """``uv tool install`` reads the test index, and the installer is not told.

    Without this the installer sees an index of the person's own and stops there,
    before it ever looks at the list.
    """
    uv = next(
        Path(entry) / "uv"
        for entry in machine.env["PATH"].split(os.pathsep)
        if (Path(entry) / "uv").exists()
    )
    real = uv.resolve()
    uv.unlink()
    uv.write_text(
        "#!/bin/sh\n"
        f'[ "$1 $2" = "tool install" ] && export UV_DEFAULT_INDEX={machine.index.url}/simple\n'
        f'exec "{real}" "$@"\n'
    )
    uv.chmod(0o755)


def _files(index: PackageIndex) -> set[str]:
    return {line.split()[0] for line in index.asked if line.startswith("/files/")}


def _parts(machine: Machine) -> list[Path]:
    return list((machine.home / ".onex").glob("parts*"))


def test_ac229_an_installation_takes_exactly_the_files_of_the_list(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """E1, E12."""
    publish(machine.index, NEW)
    line = terminal("-y")
    assert line.end() == 0, line.shown()
    assert installed(machine) == NEW
    assert not [one for one in machine.index.asked if one.startswith("/simple/")]
    assert {one for one in machine.index.asked if one.startswith("/pypi/")} <= {
        "/pypi/omninode-onex/json",
        f"/pypi/omninode-onex/{NEW}/json",
    }
    assert _files(machine.index) == {f"/files/{n}" for n in (_ONEX, _CHANGED, _SAME)}
    said = line.said()
    assert re.search(r"onex 0\.0\.9: 8\.0 MB, into ~/\.local/share/uv/tools", said)
    assert "Reading the exact list of parts: done (0:0" in said
    assert "Loading 3 parts: done (0:" in said
    assert _parts(machine) == []
    assert machine.leftovers() == []
    assert f"omninode-onex v{NEW}" in machine.uv("tool", "list")


@pytest.mark.parametrize("part", [_CHANGED, _ONEX])
def test_ac229_a_damaged_part_is_never_installed(
    machine: Machine, terminal: Callable[..., Terminal], part: str
) -> None:
    """E2: also when it is the package that holds the list."""
    _had(machine)
    publish(machine.index, NEW)
    machine.index.wrong[part] = "damaged"
    line = terminal("-y")
    assert line.end() == 1, line.shown()
    assert "arrived damaged twice" in line.said()
    assert f"onex {OLD} still works" in line.said()
    assert installed(machine) == OLD
    assert machine.leftovers() == []


@pytest.mark.parametrize("text", ["{not a list", '{"format": 1}'])
def test_ac229_a_list_that_cannot_be_read_changes_nothing(
    machine: Machine, terminal: Callable[..., Terminal], text: str
) -> None:
    """E2."""
    publish(machine.index, NEW, text=text)
    line = terminal("-y")
    assert line.end() == 1, line.shown()
    assert "cannot be read. Nothing was changed." in line.said(), line.shown()
    assert "Traceback" not in line.said()
    assert not machine.live.exists()


def test_ac230_an_update_loads_only_the_parts_that_differ(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """E3."""
    _had(machine)
    publish(machine.index, NEW)
    line = terminal()
    line.wait("esc cancel")
    assert "What is new" in line.shown()
    assert "Faster updates" in line.shown()
    assert f"Update to {NEW}" in line.shown()
    assert "4.0 MB" in line.shown()
    line.press(ENTER)
    line.wait("esc close")
    line.press(ESC)
    assert line.end() == 0, line.shown()
    assert installed(machine) == NEW
    assert _files(machine.index) == {f"/files/{_ONEX}", f"/files/{_CHANGED}"}
    assert _parts(machine) == []


@pytest.mark.parametrize("server", ["gives the rest", "sends the whole file"])
def test_ac230_a_stopped_load_goes_on_where_it_stopped(
    machine: Machine, terminal: Callable[..., Terminal], server: str
) -> None:
    """E4."""
    _had(machine)
    publish(machine.index, NEW)
    machine.index.rate = 800_000
    line = terminal()
    line.wait("esc cancel")
    line.press(ENTER)
    line.until(lambda: machine.index.sent[_CHANGED] > _LARGE // 2)
    line.press("\x03")
    assert line.end(30) == 130, line.shown()
    assert line.restored()
    said = line.said()
    assert f"Stopped. onex {OLD} is still installed." in said, line.shown()
    assert re.search(r"[\d.]+ of 4\.0 MB are here already\.", said), line.shown()
    assert installed(machine) == OLD
    assert machine.leftovers() == []
    machine.index.rate = None
    machine.index.whole = server == "sends the whole file"
    machine.index.asked.clear()
    machine.index.sent.clear()
    line = terminal("-y")
    assert line.end() == 0, line.shown()
    assert installed(machine) == NEW
    assert any(" bytes=" in one for one in machine.index.asked if _CHANGED in one)
    if server == "gives the rest":
        assert machine.index.sent[_CHANGED] < _LARGE // 2 + 500_000


def test_ac231_the_numbers_are_those_of_the_bytes_that_arrived(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """E5."""
    publish(machine.index, NEW)
    machine.index.rate = 600_000
    line = terminal()
    line.wait("esc cancel")
    line.press(ENTER)
    line.wait("MB/s")
    line.wait("left")
    seen: list[float] = []
    for _ in range(4):
        time.sleep(1)
        found = re.search(r"Load\s+([\d.]+) of 8\.0 MB", line.shown())
        if found:
            seen.append(float(found.group(1)))
            sent = sum(machine.index.sent[n] for n in (_CHANGED, _SAME, _ONEX))
            assert seen[-1] <= sent / 1e6 + 0.1, line.shown()
    assert len(seen) >= 3, seen
    assert seen == sorted(seen), seen
    assert seen[-1] > seen[0], seen
    speeds = [float(n) for n in re.findall(r"([\d.]+) MB/s", line.said())]
    assert speeds, line.shown()
    assert max(speeds) < 4, speeds
    assert "Nothing on this computer is changed before the last step." in line.shown()
    machine.index.rate = None
    line.wait("esc close")


def test_ac231_the_speed_and_the_time_left_are_those_of_the_server(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """E5: two files come at once, and twenty seconds are counted for the steps after a first
    load."""
    publish(machine.index, NEW)
    machine.index.rate = 300_000
    line = terminal()
    line.wait("esc cancel")
    line.press(ENTER)
    line.wait(" left")
    seen = []
    for _ in range(8):
        time.sleep(1)
        numbers = re.search(
            r"([\d.]+) of ([\d.]+) MB\s+·\s+([\d.]+) MB/s.*?(\d+) seconds? left",
            line.shown(),
            re.DOTALL,
        )
        if numbers:
            seen.append([float(number) for number in numbers.groups()])
    assert len(seen) >= 4, line.shown()
    assert 0.5 < max(speed for _, _, speed, _ in seen) / 0.6 < 1.5, seen
    for there, everything, speed, left in seen:
        rest = everything - there
        slowest, fastest = max(speed - 0.05, 0.01), speed + 0.05  # one digit is shown
        assert rest / fastest + 18 <= left <= rest / slowest + 22, seen
    machine.index.rate = None
    line.wait("esc close")


def test_ac231_a_narrow_window_has_one_row_for_each_step(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """E5, in the narrowest window that has a menu."""
    publish(machine.index, NEW)
    machine.index.rate = 600_000
    line = terminal(width=60)
    line.wait("esc cancel")
    line.press(ENTER)
    line.wait("MB/s")
    line.wait(" left")
    rows = [row.strip() for row in line.shown().splitlines()]
    for row in (
        r"\u2713 +Read the exact list of parts +\d:\d\d",
        r"\u25cf +Load +[\d.]+ of 8\.0 MB +\u00b7 +[\d.]+ [KM]B/s",
        r"\u2588+ +\d+% +.+ left",
        r"ctrl\+c stops\. What is loaded is kept for the next try\.",
    ):
        assert any(re.fullmatch(row, one) for one in rows), line.shown()
    machine.index.rate = None
    line.wait("esc close")


def test_ac231_no_time_is_claimed_while_nothing_arrives(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """E5."""
    publish(machine.index, NEW)
    machine.index.rate = 60_000
    line = terminal()
    line.wait("esc cancel")
    line.press(ENTER)
    line.wait("Your connection is slow right now")
    machine.index.rate = 1
    # Two or three files load at once, each at this speed.
    slow = r"Your connection is slow right now \((\d\d KB|100 KB|0\.[1-4] MB) per second\)\."
    assert re.search(slow, line.said()), line.shown()
    line.until(lambda: "nothing arrives right now" in line.shown(), 60)
    assert " left" not in line.shown(), line.shown()
    # At this width a bar of the usual length and these words need two rows.
    line.resize(72)
    line.until(
        lambda: any(
            re.fullmatch(r"\u2588+ +\d+% +nothing arrives right now", row.strip())
            for row in line.shown().splitlines()
        ),
        10,
    )
    line.press("\x03")
    assert line.end(30) == 130, line.shown()


def test_ac228_a_long_load_is_explained_by_what_takes_long(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """F5: the list is there, so it is the load that takes long and not the index."""
    _had(machine)
    publish(machine.index, NEW)
    machine.index.rate = 200_000
    line = terminal("-y", script=render(LONG_SECONDS="8"))
    line.wait("The download takes a while from here.")
    line.wait(f"You can stop at any time: onex {OLD} keeps working until")
    machine.index.rate = None
    assert line.end() == 0, line.shown()
    said = line.said()
    assert said.count("takes a while from here") == 1, said
    assert "answers slowly" not in said, said
    assert installed(machine) == NEW


def test_ac228_nothing_that_is_no_longer_true_stands_below_the_steps(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """F5: a minute is over when the new onex is put together."""
    publish(machine.index, NEW)
    line = terminal(script=render(LONG_SECONDS="1"))
    line.wait("esc cancel")
    line.press(ENTER)
    line.wait("esc close")
    _, steps, after = line.said().partition("Read the exact list of parts")
    assert steps, line.shown()
    assert "answers slowly" not in after, after
    assert "Installing" not in line.shown(), line.shown()
    line.press(ESC)
    assert line.end() == 0, line.shown()
    assert "Successfully added onex to $PATH" in line.shown()
    assert "For more information" in line.shown()
    rows = [row for row in line.shown().splitlines() if row]
    assert [row for row in rows if not row.startswith(" ")] == [], line.shown()


def test_ac228_the_time_goes_on_while_the_new_onex_starts_for_the_first_time(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """E16: a Mac looks at every new file then, which takes ten seconds and more."""
    publish(machine.index, NEW, starts_after=6)
    line = terminal()
    line.wait("esc cancel")
    line.press(ENTER)
    row = re.compile(r"● +Put together and check +0:0[5-9]")
    line.until(lambda: bool(row.search(line.shown())))
    line.wait(f"onex {NEW} is installed.", 60)


@pytest.mark.parametrize("width", [100, 60])
def test_ac231_python_is_named_while_it_is_loaded(
    machine: Machine, terminal: Callable[..., Terminal], width: int
) -> None:
    """E5: uv brings the Python that onex runs on, and it is not "1 large file"."""
    publish(machine.index, NEW)
    uv = next(
        Path(entry) / "uv"
        for entry in machine.env["PATH"].split(os.pathsep)
        if (Path(entry) / "uv").exists()
    )
    real, there, go_on = uv.resolve(), machine.root / "there", machine.root / "go-on"
    file = "cpython-3.12.16-any-none (download)"
    uv.unlink()
    uv.write_text(
        "#!/bin/sh\n"
        f'if [ ! -e "{there}" ]; then case "$1 $2" in\n'
        '"python find") echo "error: No interpreter found" >&2; exit 2 ;;\n'
        f'"run --no-project") echo "Downloading {file} (24.1MiB)" >&2\n'
        f'while [ ! -e "{go_on}" ]; do sleep 0.1; done\n'
        f'echo " Downloaded {file}" >&2; : > "{there}"; exit 0 ;;\n'
        "esac; fi\n"
        f'exec "{real}" "$@"\n'
    )
    uv.chmod(0o755)
    line = terminal(width=width)
    line.wait("esc cancel")
    line.press(ENTER)
    try:
        line.until(
            lambda: bool(re.search(r"Downloading Python, 0:0[2-9]", line.shown()))
        )
        assert "large file" not in line.said(), line.shown()
    finally:
        go_on.touch()
    line.wait("esc close")
    line.press(ESC)
    assert line.end() == 0, line.shown()
    assert installed(machine) == NEW


def test_ac228_a_lost_connection_keeps_the_onex_that_works(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """E6."""
    _had(machine)
    publish(machine.index, NEW)
    machine.index.rate = 800_000
    line = terminal("-y")
    line.until(lambda: machine.index.sent[_CHANGED] > _LARGE // 2)
    machine.index.gone = True
    assert line.end(150) == 1, line.shown()
    assert f"onex {OLD} still works" in line.said(), line.shown()
    assert installed(machine) == OLD


def test_ac236_what_stopped_the_load_stands_as_in_the_other_pictures(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """The picture "offline": what happened, what to look at, and what still works."""
    _had(machine)
    publish(machine.index, NEW)
    machine.index.wrong[_CHANGED] = "403"
    line = terminal()
    line.wait("esc cancel")
    line.press(ENTER)
    line.wait("Try again")
    rows = [row.strip() for row in line.shown().splitlines()]
    at = rows.index(f"The package index refused a file of onex {NEW}.")
    assert rows[at + 1 : at + 4] == [
        "",
        "A company network may block it.",
        f"Nothing was changed. onex {OLD} still works.",
    ], line.shown()


@pytest.mark.parametrize("part", [_CHANGED, _ONEX])
def test_ac236_files_that_are_blocked_are_said(
    machine: Machine, terminal: Callable[..., Terminal], part: str
) -> None:
    """E6: also when it is the package that holds the list."""
    publish(machine.index, NEW)
    machine.index.wrong[part] = "403"
    line = terminal("-y")
    assert line.end() == 1, line.shown()
    assert "refused a file" in line.said()
    assert "company network" in line.said()
    assert not machine.live.exists()


@pytest.mark.parametrize(
    "why", ["no list", "not for this computer", "system too old", "own index", "added"]
)
def test_ac237_without_the_list_onex_installs_as_before(
    machine: Machine, terminal: Callable[..., Terminal], why: str
) -> None:
    """E7."""
    how: dict[str, Any] = {
        "no list": {"listed": ""},
        "not for this computer": {"listed": "another-system"},
        "system too old": {"oldest": "99.0"},
    }.get(why, {})
    if why == "added":
        _had(machine)
        machine.index.add("added-part", "3.0", {"added_part.py": ""})
        machine.env["UV_DEFAULT_INDEX"] = f"{machine.index.url}/simple"
        machine.uv("tool", "uninstall", "omninode-onex")
        machine.install(_python(PYTHON), "--with", "added-part")
    publish(machine.index, NEW, **how)
    # uv reads its packages from this computer: there is no other place in a test.
    if why in ("own index", "added"):
        machine.env["UV_DEFAULT_INDEX"] = f"{machine.index.url}/simple"
    else:
        _uv_reads_from_here(machine)
    machine.index.asked.clear()
    line = terminal("-y")
    assert line.end() == 0, line.shown()
    assert installed(machine) == NEW
    assert any(one.startswith("/simple/") for one in machine.index.asked)
    assert " MB" not in line.said(), line.shown()
    assert "Installing onex's packages: done" in line.said()
    log = (machine.home / ".onex" / "install.log").read_text()
    reason = {
        "no list": "without the list: the release has no list",
        "not for this computer": "no list for this computer",
        "system too old": "no list for this computer",
        "own index": "uv has a place of its own to load from",
    }.get(why)
    if reason:
        assert reason in log
    if why == "added":
        assert list(machine.live.rglob("added_part.py"))


def test_ac236_too_little_space_is_said_before_anything_is_loaded(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """E8."""
    publish(machine.index, NEW, unpacked=10**14)
    line = terminal("-y")
    assert line.end() == 1, line.shown()
    said = line.said()
    assert "There is not enough room on the disk." in said, line.shown()
    assert re.search(
        r"onex needs 110000\.0 GB while it installs\. [\d.]+ [MG]B are free\.", said
    )
    assert "into ~/" not in said, "it had begun already"
    assert _files(machine.index) <= {f"/files/{_ONEX}"}
    assert not machine.live.exists()


def test_ac236_too_little_space_for_an_update_is_said_before_the_parts(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """E8."""
    _had(machine)
    publish(machine.index, NEW, unpacked=10**14)
    line = terminal("-y")
    assert line.end() == 1, line.shown()
    assert "There is not enough room on the disk." in line.said(), line.shown()
    assert _files(machine.index) <= {f"/files/{_ONEX}"}
    assert installed(machine) == OLD


def test_ac236_what_an_older_version_left_makes_room(
    machine: Machine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """E8: the disk is full until the old file is gone. Only the disk is a stand-in, and uv,
    which has its turn after the load."""
    publish(machine.index, NEW)
    old = machine.home / ".onex" / "parts" / "omnimarket-0.0.1-py3-none-any.whl"
    old.parent.mkdir(parents=True)
    old.write_bytes(bytes(1_000_000))
    (tmp_path / "aside").mkdir()
    disk = shutil.disk_usage(tmp_path)
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda _: disk._replace(free=0 if old.exists() else disk.free),
    )
    monkeypatch.setattr(onex_install_program, "_put_together", lambda *_: None)
    for name in ("UV_DEFAULT_INDEX", "UV_INDEX_URL", "UV_INDEX"):
        monkeypatch.delenv(name, raising=False)
    code = onex_install_program.load_command(
        argparse.Namespace(
            uv="uv",
            opener=urllib.request.urlopen,
            pages=f"{machine.index.url}/pypi",
            package="omninode-onex",
            version=NEW,
            python=PYTHON,
            live=str(machine.live),
            aside=str(tmp_path / "aside"),
            home=str(machine.home),
            kept="Nothing was changed.",
            log=str(tmp_path / "log"),
            all=False,
            seconds=0,
            over=5,
            after=1,
            finish=6,
        )
    )
    assert code == 0, capsys.readouterr().out
    assert (old.parent / _CHANGED).exists()


def test_ac229_ac236_two_installers_at_the_same_time_both_end_well(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """E9."""
    publish(machine.index, NEW)
    machine.index.rate = 2_000_000
    first = terminal("-y")
    time.sleep(1)
    second = terminal("-y")
    assert first.end(150) == 0, first.shown()
    code = second.end(150)
    assert installed(machine) == NEW
    assert code == 0 or "another installation" in second.said(), second.shown()
    assert machine.leftovers() == []


def test_ac236_an_installer_waits_a_moment_for_another_installation(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """E9: another one holds uv's lock when this one has loaded everything, and ends soon."""
    _had(machine)
    publish(machine.index, NEW)
    machine.index.rate = 2_000_000
    with (machine.live.parent / ".lock").open("a") as lock:
        line = terminal("-y")
        line.until(lambda: machine.index.sent[_CHANGED] > 100_000)
        fcntl.flock(lock, fcntl.LOCK_EX)
        machine.index.rate = None
        line.wait("Loading 2 parts: done", 30)
        line.stays(2)
    assert line.end() == 0, line.shown()
    assert installed(machine) == NEW


def test_ac236_a_first_installation_says_that_another_one_runs(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """E9: uv's lock is held all the time, and there is no onex yet to try it with."""
    publish(machine.index, NEW)
    machine.live.parent.mkdir(parents=True)
    with (machine.live.parent / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        line = terminal("-y")
        assert line.end(60) == 1, line.shown()
    assert "another installation is running" in line.said()
    assert "Nothing was installed." in line.said()
    assert not machine.live.exists()
    assert _files(machine.index) <= {f"/files/{_ONEX}"}, "it was seen after the load"


def test_ac236_an_update_says_that_another_installation_runs_before_the_parts(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """E9."""
    _had(machine)
    publish(machine.index, NEW)
    with (machine.live.parent / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        line = terminal("-y")
        assert line.end(60) == 1, line.shown()
    assert "another installation is running" in line.said()
    assert _files(machine.index) <= {f"/files/{_ONEX}"}, "it was seen after the load"
    assert installed(machine) == OLD


def test_ac229_with_nothing_left_to_load_another_installation_is_waited_for(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """E9: often it is this same installation, begun in two windows."""
    publish(machine.index, NEW)
    parts = machine.home / ".onex" / "parts"
    parts.mkdir(parents=True)
    for name in (_ONEX, _CHANGED, "same_part-1.0-py3-none-any.whl"):
        shutil.copy(machine.index.folder / name, parts / name)
    machine.live.parent.mkdir(parents=True)
    with (machine.live.parent / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        line = terminal("-y")
        line.wait("Loading 3 parts: done", 30)
        line.stays(4)
    assert line.end() == 0, line.shown()
    assert installed(machine) == NEW


def test_ac236_without_the_list_another_installation_is_said_too(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """E7, E9: uv itself loads every part before it sees the lock."""
    publish(machine.index, NEW, listed="")
    _uv_reads_from_here(machine)
    machine.live.parent.mkdir(parents=True)
    with (machine.live.parent / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        line = terminal("-y")
        assert line.end(60) == 1, line.shown()
    assert "another installation is running" in line.said()
    assert "Nothing was installed." in line.said()
    assert _files(machine.index) <= {f"/files/{_ONEX}"}, "it was seen after the load"
    assert not machine.live.exists()


def test_ac235_repair_loads_every_part_again(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """E15."""
    _had(machine)
    (part,) = machine.live.glob("lib/python*/site-packages/omnimarket/large.bin")
    right = part.read_bytes()
    part.write_bytes(b"damaged")
    line = terminal()
    line.wait("Repair it")
    line.press(DOWN, ENTER)
    line.wait("is installed. It took")
    line.press(ESC)
    assert line.end() == 0, line.shown()
    assert part.read_bytes() == right


@pytest.fixture
def task(machine: Machine) -> Iterator[Callable[[], None]]:
    """A task that runs with the installed onex, as onex holds its files; call to end it."""
    _had(machine)
    publish(machine.index, NEW)
    folder = os.open(machine.live, os.O_RDONLY)
    try:
        fcntl.flock(folder, fcntl.LOCK_SH)
        yield lambda: fcntl.flock(folder, fcntl.LOCK_UN)
    finally:
        os.close(folder)


_WAITS = "Waiting until your running task is done"


@pytest.mark.parametrize("args", [("-y",), ()], ids=["-y", "asked"])
def test_ac233_the_files_of_a_running_task_stay(
    machine: Machine,
    terminal: Callable[..., Terminal],
    task: Callable[[], None],
    args: tuple[str, ...],
) -> None:
    """E13."""
    line = terminal(*args)
    if not args:
        line.wait("esc cancel")
        line.press(ENTER)
    line.wait(_WAITS)
    line.stays()
    assert installed(machine) == OLD
    assert other_tools_can_be_installed(machine)
    assert line.said().count(_WAITS) == 1 or not args, line.shown()
    task()
    line.wait("is installed. It took")
    if not args:
        line.wait("esc close")
        line.press(ESC)
    assert line.end() == 0, line.shown()
    assert installed(machine) == NEW
    assert machine.leftovers() == []


def test_ac233_the_wait_for_a_task_can_be_stopped(
    machine: Machine, terminal: Callable[..., Terminal], task: Callable[[], None]
) -> None:
    """E13."""
    line = terminal()
    line.wait("esc cancel")
    line.press(ENTER)
    line.wait(_WAITS)
    line.press("\x03")
    assert line.end(20) == 130, line.shown()
    assert line.restored()
    assert f"Stopped. onex {OLD} is still installed." in line.said(), line.shown()
    task()
    time.sleep(1)
    assert installed(machine) == OLD
    assert machine.leftovers() == []


def test_ac235_tab_knows_the_commands_of_the_new_onex(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """E14."""
    _had(machine)
    publish(machine.index, NEW)
    kept = machine.home / ".onex" / "completion.bash"
    kept.parent.mkdir(exist_ok=True)
    kept.write_text("of the old onex\n")
    line = terminal("-y")
    assert line.end() == 0, line.shown()
    assert kept.read_text() == f"onex {NEW}\n"
    assert not (kept.parent / "completion.zsh").exists()


def test_ac228_a_new_version_that_does_not_start_replaces_nothing(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """E10."""
    _had(machine)
    publish(machine.index, NEW, parts=_BROKEN)
    line = terminal("-y")
    assert line.end() == 1, line.shown()
    assert f"onex {NEW} cannot start on this computer" in line.said()
    assert installed(machine) == OLD
    assert machine.leftovers() == []


def test_ac236_a_withdrawn_version_is_not_installed(
    machine: Machine, terminal: Callable[..., Terminal]
) -> None:
    """E10."""
    _had(machine)
    publish(machine.index, NEW)
    machine.index.withdrawn.add(NEW)
    line = terminal("-y")
    assert line.end() == 1, line.shown()
    assert "was withdrawn" in line.said(), line.shown()
    assert installed(machine) == OLD


def test_ac236_the_sentences_are_those_of_onex_update() -> None:
    """E11."""
    from omnimarket.handlers import onex_install_program as program

    design = (
        Path(__file__).resolve().parents[2]
        / "src/omnimarket/nodes/node_onex_setup_effect/tui_design.yaml"
    )
    words = yaml.safe_load(design.read_text(encoding="utf-8"))["words"]
    for kind, sentence in program.SENTENCES.items():
        theirs = words[f"update_load_{kind}"]
        ours = sentence.split("{kept}")[0].rstrip(" .:")
        assert theirs.replace("{target}", "{version}").startswith(ours), kind
    script = render()
    for name in ("update_slow", "update_still_short", "update_step_waiting"):
        assert words[name].partition(" (")[0] in script, name
    assert set(program.SENTENCES) == {
        key.removeprefix("update_load_")
        for key in words
        if key.startswith("update_load_")
    }
