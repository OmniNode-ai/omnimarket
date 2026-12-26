# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An update of onex takes exactly the files that the new version names (OMN-26620 AC229,
AC230, AC237).

The real ``onex update`` with the real uv, a package index on this computer that counts what
it is asked, and tiny packages. On 2026-12-24 uv needed seven minutes on a slow line only to
choose versions, for a release in which two packages of 179 differ.

Failure modes, listed before the code:
  U1  the package index is read again for every package, or more files are loaded than differ.
  U2  a file that is not the one of the list is installed.
  U3  an update that was stopped starts again from nothing, or its files stay for ever:
      also when it was stopped after the new onex had its place.
  U4  the installed onex changes while the new one is prepared, for they share their files.
  U5  uv does not know the new onex any more, or what an update no longer needs stays in it.
  U6  a package that a person added is lost, or a company's own package index is passed by.
  U7  a release without a list, or a list without this computer, cannot be installed.
  U8  the installed onex runs on another Python: its packages do not fit the new one.
  U9  a version that was withdrawn is installed.
  U10 a compiled file of the old onex stands for the new one: Python takes it when both
      sources have the same size and were written in the same second.
  U11 the update works, but another onex comes first in PATH: whoever types onex gets that
      one, and nothing says why the version is the old one. Or a link to this onex is taken
      for another one.
"""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from omnimarket.handlers.exact_parts import this_system
from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import PYTHON
from tests.e2e.slow_package_index import PackageIndex
from tests.e2e.test_onex_update_keeps_onex_omn26620_e2e import (
    _PARTS,
    NEW,
    OLD,
    Machine,
    _python,
    _until,
)

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(300)]

_LARGE = 2_000_000
#: One load of the large part, and what was on its way when it was stopped. From the start
#: again three million bytes would be sent.
_ONCE = 1.4 * _LARGE
_ONEX = f"omninode_onex-{NEW}-py3-none-any.whl"
_CHANGED = f"omnimarket-{NEW}-py3-none-any.whl"
_SAME = "same_part-1.0-py3-none-any.whl"


def _row(index: PackageIndex, name: str, version: str) -> list[object]:
    wheel = index.wheel(name, version)
    content = wheel.read_bytes()
    address = f"{index.url}/files/{wheel.name}"
    digest = hashlib.sha256(content).hexdigest()
    return [name, version, address, len(content), digest, 2 * len(content)]


def _publish(
    index: PackageIndex,
    version: str,
    *,
    listed: str = "this computer",
    oldest: str = "2.0",
    python: str = PYTHON,
) -> None:
    """A version of onex with a part that changes, one that does not, and one that only
    another system needs."""
    index.add(
        "omnimarket", version, {**_PARTS, "omnimarket/large.bin": os.urandom(_LARGE)}
    )
    files = {"onex_program.py": f"def main():\n    print('onex {version}')\n"}
    if listed:
        index.add("other-part", "1.0", {"other_part.py": ""})
        rows = [
            _row(index, "omnimarket", version),
            _row(index, "same-part", "1.0"),
            _row(index, "other-part", "1.0"),
        ]
        here = this_system()[0] if listed == "this computer" else listed
        said = {
            "format": 1,
            "python": python,
            "news": ["Faster updates"],
            "files": rows,
            "systems": {
                here: {"oldest": oldest, "files": [0, 1]},
                "one-more-system": {"oldest": "2.0", "files": [0, 2]},
            },
        }
        place = f"omninode_onex-{version}.dist-info/extra_metadata/parts.json"
        files[place] = json.dumps(said)
    index.add(
        "omninode-onex",
        version,
        files,
        requires=[f"omnimarket=={version}", "same-part==1.0"],
        commands={"onex": "onex_program:main"},
    )


@pytest.fixture
def machine(tmp_path: Path) -> Iterator[Machine]:
    with PackageIndex(tmp_path / "wheels") as index:
        index.add(
            "same-part", "1.0", {"same_part.py": "", "same.bin": os.urandom(_LARGE)}
        )
        _publish(index, OLD)
        made = Machine(tmp_path, index)
        made.install(_python(PYTHON))
        index.asked.clear()
        index.sent.clear()
        yield made


def _update(machine: Machine, *args: str, **env: str) -> subprocess.Popen[str]:
    """onex update on a computer whose uv has no package index of its own."""
    machine.env.pop("UV_DEFAULT_INDEX", None)
    return machine.update(*args, **env)


def _done(running: subprocess.Popen[str]) -> str:
    said = running.communicate(timeout=120)[0]
    assert running.returncode == 0, said
    return said


def _files(index: PackageIndex) -> list[str]:
    return [line for line in index.asked if line.startswith("/files/")]


def test_ac229_an_update_reads_no_page_but_that_of_onex(machine: Machine) -> None:
    """U1, U5."""
    _publish(machine.index, NEW)
    _done(_update(machine))
    assert machine.onex() == f"onex {NEW}"
    assert sorted(set(machine.index.asked)) == sorted(
        [
            "/pypi/omninode-onex/json",
            f"/pypi/omninode-onex/{NEW}/json",
            f"/files/{_ONEX}",
            f"/files/{_CHANGED}",
        ]
    )
    assert machine.leftovers() == []
    assert not list((machine.home / ".onex").glob("parts*")), "loaded files stay behind"
    assert f"omninode-onex v{NEW}" in machine.uv("tool", "list")
    machine.uv("tool", "uninstall", "omninode-onex")
    assert machine.onex() == "no onex"


def test_ac229_a_damaged_part_is_never_installed(machine: Machine) -> None:
    """U2."""
    _publish(machine.index, NEW)
    machine.index.wrong[_CHANGED] = "damaged"
    running = _update(machine)
    said = running.communicate(timeout=120)[0]
    assert running.returncode == 1, said
    assert f"onex {OLD} still works" in said, said
    assert machine.onex() == f"onex {OLD}"
    assert machine.leftovers() == []


def test_ac229_a_damaged_list_is_never_used(machine: Machine) -> None:
    """U2: the package that holds the list is not the one of the package index."""
    _publish(machine.index, NEW)
    machine.index.wrong[_ONEX] = "damaged"
    running = _update(machine)
    said = running.communicate(timeout=120)[0]
    assert running.returncode == 1, said
    assert f"onex {OLD} still works." in said, said
    assert machine.onex() == f"onex {OLD}"


def test_ac230_files_that_no_update_needs_any_more_go(machine: Machine) -> None:
    """U3."""
    parts = machine.home / ".onex" / "parts"
    parts.mkdir(parents=True)
    (parts / _CHANGED).touch()
    for asked in (("--check",), ("--to", OLD)):
        _done(_update(machine, *asked))
        assert parts.exists(), "nobody asked for that"
    assert "already installed" in _done(_update(machine))
    assert not parts.exists()


def test_ac230_a_stopped_update_goes_on_where_it_stopped(machine: Machine) -> None:
    """U3."""
    _publish(machine.index, NEW)
    machine.index.rate = 500_000
    running = _update(machine)
    assert _until(lambda: machine.index.sent[_CHANGED] > _LARGE // 2)
    running.send_signal(signal.SIGINT)
    said = running.communicate(timeout=30)[0]
    assert running.returncode == 130, said
    assert f"onex {OLD} is still installed" in said, said
    assert machine.onex() == f"onex {OLD}"
    machine.index.rate = None
    _done(_update(machine))
    assert machine.onex() == f"onex {NEW}"
    assert machine.index.sent[_CHANGED] < _ONCE, dict(machine.index.sent)


def test_ac229_the_installed_onex_does_not_change_meanwhile(machine: Machine) -> None:
    """U4: the new one is prepared and cannot start; every file of the old one is the same."""

    def state() -> dict[str, str]:
        return {
            str(path.relative_to(machine.live)): hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
            for path in sorted(machine.live.rglob("*"))
            if path.is_file() and not path.is_symlink() and path.suffix != ".pyc"
        }

    before = state()
    broken = {
        **_PARTS,
        "omnibase_core/cli/cli_commands.py": "raise ImportError('no')\n",
    }
    machine.index.add("omnimarket", NEW, broken)
    parts = [
        _row(machine.index, "omnimarket", NEW),
        _row(machine.index, "same-part", "1.0"),
    ]
    said = {
        "format": 1,
        "python": PYTHON,
        "files": parts,
        "systems": {this_system()[0]: {"oldest": "2.0", "files": [0, 1]}},
    }
    machine.index.add(
        "omninode-onex",
        NEW,
        {
            "onex_program.py": "",
            f"omninode_onex-{NEW}.dist-info/extra_metadata/parts.json": json.dumps(
                said
            ),
        },
        requires=[f"omnimarket=={NEW}", "same-part==1.0"],
        commands={"onex": "onex_program:main"},
    )
    running = _update(machine)
    told = running.communicate(timeout=120)[0]
    assert running.returncode == 1, told
    assert f"onex {NEW} cannot start on this computer" in told, told
    assert state() == before
    assert machine.leftovers() == []


def test_ac229_a_compiled_file_of_the_old_onex_is_not_taken_for_the_new_one(
    machine: Machine,
) -> None:
    """U10: with a compiled file for which Python never looks at the source."""
    (program,) = machine.live.rglob("onex_program.py")
    way = "invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH"
    subprocess.run(
        [
            *(str(machine.live / "bin" / "python"), "-c"),
            f"import py_compile, sys; py_compile.compile(sys.argv[1], {way})",
            str(program),
        ],
        check=True,
    )
    _publish(machine.index, NEW)
    _done(_update(machine))
    assert machine.onex() == f"onex {NEW}"


def test_ac229_a_part_that_is_no_longer_needed_goes(machine: Machine) -> None:
    """U5."""
    _publish(machine.index, NEW)
    text = machine.index.wheel("omninode-onex", NEW)
    assert text.exists()
    machine.index.add("omnimarket", "0.0.10", dict(_PARTS))
    said = {
        "format": 1,
        "python": PYTHON,
        "files": [_row(machine.index, "omnimarket", "0.0.10")],
        "systems": {this_system()[0]: {"oldest": "2.0", "files": [0]}},
    }
    machine.index.add(
        "omninode-onex",
        "0.0.10",
        {
            "onex_program.py": "def main():\n    print('onex 0.0.10')\n",
            "omninode_onex-0.0.10.dist-info/extra_metadata/parts.json": json.dumps(
                said
            ),
        },
        requires=["omnimarket==0.0.10"],
        commands={"onex": "onex_program:main", "onex-two": "onex_program:main"},
    )
    _done(_update(machine))
    assert machine.onex() == "onex 0.0.10"
    assert machine.onex("onex-two") == "onex 0.0.10"
    assert not list(machine.live.rglob("same_part.py"))


@pytest.mark.parametrize(
    "why", ["no list", "not for this computer", "own index", "own settings", "added"]
)
def test_ac237_without_the_list_onex_updates_as_before(
    machine: Machine, why: str
) -> None:
    """U6, U7."""
    listed = {"no list": "", "not for this computer": "another-system"}
    if why == "added":
        machine.index.add("added-part", "3.0", {"added_part.py": ""})
        machine.uv("tool", "uninstall", "omninode-onex")
        machine.install(_python(PYTHON), "--with", "added-part")
    _publish(machine.index, NEW, listed=listed.get(why, "this computer"))
    if why == "own settings":
        del machine.env["UV_DEFAULT_INDEX"]
        own = machine.home / ".config" / "uv" / "uv.toml"
        own.parent.mkdir(parents=True)
        own.write_text(f'index-url = "{machine.index.url}/simple"\n')
    machine.index.asked.clear()
    said = _done(
        machine.update()
    )  # its uv has an index of its own, as a company sets it
    assert machine.onex() == f"onex {NEW}"
    assert any(line.startswith("/simple/") for line in machine.index.asked)
    assert "MB" not in said, said
    if why == "added":
        assert list(machine.live.rglob("added_part.py"))


def test_ac229_an_onex_on_another_python_gets_all_parts(machine: Machine) -> None:
    """U8."""
    other = "3.13"
    machine.uv("tool", "uninstall", "omninode-onex")
    machine.install(_python(other))
    _publish(machine.index, NEW)
    machine.index.asked.clear()
    _done(_update(machine))
    assert machine.onex() == f"onex {NEW}"
    assert (machine.live / "lib" / f"python{PYTHON}").is_dir()
    loaded = {line.split()[0] for line in _files(machine.index)}
    assert loaded == {f"/files/{name}" for name in (_ONEX, _CHANGED, _SAME)}


@pytest.mark.parametrize(
    "first", ["another onex", "another onex, not from the root", "a link", "this onex"]
)
def test_ac236_another_onex_that_comes_first_in_path_is_named(
    machine: Machine, first: str
) -> None:
    """U11."""
    _publish(machine.index, NEW)
    other = machine.root / "other"
    other.mkdir()
    if first == "a link":
        (other / "onex").symlink_to(machine.launchers / "onex")
    else:
        (other / "onex").write_text("#!/bin/sh\n")
        (other / "onex").chmod(0o755)
    places = [str(other), str(machine.launchers)]
    if first == "this onex":
        places.reverse()
    elif first.endswith("root"):
        places[0] = os.path.relpath(other)
    path = ":".join([*places, machine.env["PATH"]])
    said = " ".join(_done(_update(machine, PATH=path)).split())
    own = machine.launchers / "onex"
    named = f"When you type onex, {other / 'onex'} starts, and not {own}, which this"
    assert (named in said) is first.startswith("another onex"), said
    assert ("When you type onex" in said) is (named in said), said
    assert machine.onex() == f"onex {NEW}"


def test_ac236_a_withdrawn_version_is_not_installed(machine: Machine) -> None:
    """U9."""
    _publish(machine.index, NEW)
    machine.index.withdrawn.add(NEW)
    running = _update(machine)
    said = running.communicate(timeout=60)[0]
    assert running.returncode == 1, said
    assert "was withdrawn" in said, said
    assert machine.onex() == f"onex {OLD}"


def test_ac229_two_updates_at_the_same_time_both_end_well(machine: Machine) -> None:
    """The files are loaded once, and the second finds the new onex in place."""
    _publish(machine.index, NEW)
    machine.index.rate = 1_000_000
    first = _update(machine)
    time.sleep(0.5)
    second = _update(machine)
    _done(first)
    _done(second)
    assert machine.onex() == f"onex {NEW}"
    assert machine.index.sent[_CHANGED] < _ONCE, dict(machine.index.sent)
    assert machine.leftovers() == []
