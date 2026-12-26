# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the install line does in Python (OMN-26620 AC229 to AC231, AC236, AC237).

The installer carries this module and the shared ones it uses as text, writes them into
its temporary folder and runs them with the Python that uv brought. So the install line
takes the same files, in the same way and with the same words as onex update.

load has the files of onex's list and puts the new onex together beside the installed one.
It says what happens in short lines, which the script draws. It ends with NO_LIST where the
list cannot be used: then uv chooses, as it always did. place puts the new onex in the
place of the installed one, in one step and not while a task runs with the installed one.
Their command line is runtime_onex_install_program of node_onex_installer_render_compute.

Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any, NamedTuple

from omnimarket.handlers import exact_parts
from omnimarket.handlers.added_completion import added_completion, renew_completion
from omnimarket.handlers.exact_environment import (
    can_start_from,
    megabytes,
    own_settings,
    own_way_of_loading,
    record,
    room_needed,
    second_name,
    sync_command,
)
from omnimarket.handlers.exact_parts import (
    Pace,
    Part,
    PartsError,
    clear,
    in_use,
    listed,
    load,
    loaded,
    read_list,
    this_system,
)
from omnimarket.handlers.tool_environment_swap import (
    between_tasks,
    installation_runs,
    only_installation,
    put_in_place,
)

__all__ = ["BUSY", "NO_LIST", "SENTENCES", "load_command", "place_command"]

#: Another installation runs.
BUSY = 3
#: Another program has the place of a command.
TAKEN = 4
#: The folder of the commands cannot be written.
NO_COMMANDS = 5
#: The list cannot be used here.
NO_LIST = 10
#: The pause before something is tried or looked at again.
_PAUSE = 0.5

#: Why the files did not arrive, in the words of onex update. {kept} says which onex is there.
SENTENCES = {
    "offline": "The files of onex {version} cannot be reached. Is this computer online? "
    "A company network may block them. {kept}",
    "server": "The package index has trouble right now. The files of onex {version} did "
    "not arrive. Try again in a while. {kept}",
    "proxy": "Your proxy does not let the files of onex {version} through. Check the proxy "
    "settings of this computer. {kept}",
    "certificate": "Your network uses a certificate that Python does not know. Set "
    "SSL_CERT_FILE to the file with your company's certificate, then try again. {kept}",
    "gone": "A file of onex {version} is no longer there. Try again when a newer version "
    "is out. {kept}",
    "refused": "The package index refused a file of onex {version}. A company network may "
    "block it. {kept}",
    "damaged": "A file of onex {version} arrived damaged twice, so it was not installed. "
    "Try again in a while. {kept}",
    "space": "The disk became full, and nothing was changed. Make room, then try again: "
    "what has arrived is kept. {kept}",
    "folder": "onex cannot write to {folder}. Check that the folder is yours, then try "
    "again. {kept}",
    "list": "The list of files that onex {version} brings cannot be read. {kept}",
}


class _NoListError(Exception):
    """Why uv has to choose the packages."""


class _FailedError(Exception):
    """A sentence for the person, and the word for what happened."""

    def __init__(self, kind: str, sentence: str) -> None:
        super().__init__(sentence)
        self.kind = kind
        self.sentence = sentence


class _Release(NamedTuple):
    parts: tuple[Part, ...]


def _say(*words: object) -> None:
    sys.stdout.write(" ".join(str(word) for word in words) + "\n")
    sys.stdout.flush()


def _log(options: argparse.Namespace, line: object) -> None:
    with contextlib.suppress(OSError), Path(options.log).open("a") as stream:
        stream.write(f"{line}\n")


def _shown(folder: Path, home: str) -> str:
    text = str(folder)
    return "~" + text[len(home) :] if text.startswith(f"{home}/") else text


def _failed(options: argparse.Namespace, kind: str) -> _FailedError:
    folder = _shown(Path(options.home) / ".onex" / "parts", options.home)
    sentence = SENTENCES[kind].format(
        version=options.version, kept=options.kept, folder=folder
    )
    return _FailedError(kind, sentence)


def _page(options: argparse.Namespace) -> dict[str, Any]:
    """What the package index says about this version of onex."""
    url = f"{options.pages.rstrip('/')}/{options.package}/{options.version}/json"
    request = urllib.request.Request(url, headers={"User-Agent": "onex"})
    for last in (False, False, True):
        try:
            with options.opener(
                request, timeout=exact_parts.SILENCE, context=exact_parts.trusted()
            ) as answer:
                return dict(json.loads(answer.read()))
        except (urllib.error.URLError, OSError) as error:
            _log(options, f"{url}: {error!r}")
            if isinstance(error, urllib.error.HTTPError) and error.code == 404:
                raise _NoListError("the index has no page of this version") from error
            if last:
                raise _failed(options, exact_parts.reason(error, url)) from error
            time.sleep(_PAUSE)
    raise AssertionError("unreachable")


def _release(options: argparse.Namespace, folder: Path) -> _Release:
    """onex itself and the parts its list names for this computer."""
    if own_way_of_loading(os.environ, Path(options.home)):
        raise _NoListError("uv has a place of its own to load from")
    try:
        files = [
            file
            for file in _page(options)["urls"]
            if file["packagetype"] == "bdist_wheel"
        ]
        if files and all(file.get("yanked") for file in files):
            raise _FailedError(
                "withdrawn",
                f"onex {options.version} was withdrawn after its release. {options.kept}",
            )
        if not files:
            raise _NoListError("the release has no list")
        own = files[0]
        itself = Part(
            options.package,
            options.version,
            str(own["url"]),
            int(own["size"]),
            str(own["digests"]["sha256"]),
        )
        load([itself], folder, opener=options.opener)
        content = (folder / itself.file).read_bytes()
        told = read_list(io.BytesIO(content))
        if told is None or json.loads(told) == {}:
            raise _NoListError("the release has no list")
        found = listed(told, this_system())
    except (zipfile.BadZipFile, KeyError, TypeError, ValueError) as error:
        _log(options, repr(error))
        raise _failed(options, "list") from error
    if found is None or found.python != options.python:
        raise _NoListError("no list for this computer")
    return _Release((itself, *found.parts))


def _installed(live: Path, python: str) -> dict[str, str]:
    """The packages of the installed onex with their versions."""
    found = {}
    for place in (live / "lib" / f"python{python}" / "site-packages").glob(
        "*.dist-info"
    ):
        name, _, version = place.name.removesuffix(".dist-info").rpartition("-")
        found[_plain(name)] = version
    return found


def _plain(name: str) -> str:
    return name.lower().replace("_", "-").replace(".", "-")


def _missing(
    options: argparse.Namespace, release: _Release
) -> tuple[bool, tuple[Part, ...]]:
    """Whether the installed onex can be the start, and the parts that are not in it."""
    live = Path(options.live)
    start = not options.all and can_start_from(live, options.python)
    have = _installed(live, options.python) if start else {}
    return start, tuple(
        part for part in release.parts if have.get(_plain(part.name)) != part.version
    )


def _have_room(
    options: argparse.Namespace, missing: Sequence[Part], folder: Path
) -> None:
    beside = Path(options.aside) / "tools" / options.package
    beside.parent.mkdir(exist_ok=True)
    for place, needed in room_needed(missing, beside, folder):
        free = shutil.disk_usage(place).free
        if free < needed:
            raise _FailedError(
                "room",
                "There is not enough room on the disk. onex needs "
                f"{megabytes(needed)} while it installs. {megabytes(free)} are free. "
                f"{options.kept}",
            )


def _load(options: argparse.Namespace, missing: Sequence[Part], folder: Path) -> None:
    """Have the parts, and say how many bytes are there, how fast and how long still."""
    pace = Pace(options.over, options.after)

    def told(there: int, everything: int) -> None:
        pace.told(there)
        speed, left = pace.speed, pace.left(everything - there)
        _say(
            "load",
            there,
            everything,
            "-" if speed is None else int(speed),
            "-" if left is None else int(left + options.finish),
        )

    load(missing, folder, told, opener=options.opener)


def _run(options: argparse.Namespace, command: list[str], env: dict[str, str]) -> int:
    """uv, with its lines in the log; it ends when this program is ended."""
    with Path(options.log).open("a") as stream:
        stream.write(f"Running: {' '.join(command)}\n")
        stream.flush()
        return subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=stream,
            stderr=subprocess.STDOUT,
            env=env,
            check=False,
        ).returncode


def _put_together(
    options: argparse.Namespace,
    parts: Sequence[Part],
    from_installed: bool,
    folder: Path,
) -> None:
    """The new onex, from the loaded files and without any network."""
    live, aside = Path(options.live), Path(options.aside)
    new = aside / "tools" / options.package
    if from_installed:
        second_name(live, new)
        command = sync_command(options.uv, new, folder, parts)
    else:
        command = [
            *(options.uv, "tool", "install", "--no-progress"),
            *("--python", options.python, "--no-build", "--no-config"),
            *("--offline", "--no-index", "--find-links", str(folder)),
            f"{options.package}=={options.version}",
        ]
    env = {
        **own_settings(os.environ, aside),
        "UV_TOOL_DIR": str(aside / "tools"),
        "UV_TOOL_BIN_DIR": str(aside / "bin"),
    }
    if _run(options, command, env):
        raise _FailedError(
            "install",
            f"uv could not install onex {options.version}. {options.kept} "
            "Run the same command again.",
        )
    if from_installed:
        record(new, live, options.package, options.version, options.python)


def load_command(options: argparse.Namespace) -> int:
    """Have the parts of the release and put them together. options.opener opens an
    address; the caller hands it in, as for exact_parts.load."""
    folder, tools = Path(options.home) / ".onex" / "parts", Path(options.live).parent
    try:
        release = _release(options, folder)
        _, missing = _missing(options, release)
        rest = sum(part.size for part in missing) - loaded(missing, folder)
        if rest and installation_runs(tools):
            return BUSY  # with nothing left to load it is waited for
        _say("list", len(release.parts), len(missing))
        clear(folder, release.parts)  # of a version that is no longer wanted
        _have_room(options, missing, folder)
        _load(options, missing, folder)
        _say("together")
        with only_installation(tools, options.seconds), in_use(folder):
            # What another installation did meanwhile is looked at again.
            from_installed, missing = _missing(options, release)
            _load(options, missing, folder)
            _say("together")
            _put_together(options, release.parts, from_installed, folder)
    except _NoListError as why:
        if installation_runs(tools):
            return BUSY  # uv would load everything first
        _say("nolist", why)
        return NO_LIST
    except _FailedError as error:
        _say("fail", error.kind, error.sentence)
        return 1
    except BlockingIOError:
        return BUSY
    except PartsError as error:
        kind, detail = error.kind, error.detail
    except OSError as error:
        kind, detail = "folder", repr(error)
    else:
        return 0
    _log(options, detail)
    _say("fail", kind, _failed(options, kind).sentence)
    return 1


def _place(options: argparse.Namespace) -> None:
    """Make the new onex the installed one; without a new one, only try uv's own lock.
    While a task runs with the installed one it says so and waits."""
    live, own = Path(options.live), Path(options.home) / ".onex"
    said = False

    def task_runs() -> None:
        nonlocal said
        if not said:
            _say("waits")
        said = True
        time.sleep(_PAUSE)

    if not options.new:
        with only_installation(live.parent, options.seconds):
            return
    with between_tasks(live, options.seconds, lambda: None, task_runs):
        put_in_place(Path(options.new), live, Path(options.launchers))
        clear(own / "parts")
    added = added_completion(own.parent, os.environ)
    renew_completion(live / "bin" / "onex", added, exact_parts.SILENCE)


def place_command(options: argparse.Namespace) -> int:
    try:
        _place(options)
    except BlockingIOError:
        return BUSY
    except FileExistsError as error:
        _say(error)
        return TAKEN
    except PermissionError as error:
        if error.filename != options.launchers:
            raise
        return NO_COMMANDS
    return 0
