# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Make the environment of a new onex out of the installed one and the files that differ
(OMN-26620 AC229, AC230).

A new version of onex changes a few of its parts. The new environment starts with the files of
the installed one, as a clone or as second names for them, which takes seconds and no space,
and uv then puts the new parts into it, without any network. The installed one is not touched:
put_in_place in tool_environment_swap makes the new one the installed one later.

Standard library only, and no backticks: see exact_parts.
"""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.util
import json
import os
import shutil
import sys
import tomllib
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from omnimarket.handlers.exact_parts import Part

__all__ = [
    "can_start_from",
    "megabytes",
    "own_settings",
    "own_way_of_loading",
    "record",
    "room_needed",
    "second_name",
    "sync_command",
]

_RECEIPT = "uv-receipt.toml"
#: What tells uv to load packages in another way than from the public index.
_OWN_WAY = (
    "index",
    "index-url",
    "default-index",
    "extra-index-url",
    "find-links",
    "no-index",
    "native-tls",
    "system-certs",
)


def can_start_from(live: Path, python: str) -> bool:
    """Whether the installed environment runs on this Python and holds only onex: what a
    person added to it is not in the list. uv has to know where its commands are."""
    try:
        receipt = tomllib.loads((live / _RECEIPT).read_text(encoding="utf-8"))["tool"]
        known = _commands_in(receipt) is not None
        only_onex = known and len(receipt["requirements"]) == 1
    except (OSError, tomllib.TOMLDecodeError, KeyError, TypeError):
        return False
    return only_onex and (live / "lib" / f"python{python}" / "site-packages").is_dir()


def megabytes(size: float) -> str:
    """A size as onex shows it, in the units that the disk and the package index use."""
    if size < 100_000:
        return f"{max(1, round(size / 1000))} KB"
    if size < 10_000_000:
        return f"{size / 1_000_000:.1f} MB"
    return f"{size / 1_000_000:.0f} MB" if size < 10**9 else f"{size / 10**9:.1f} GB"


def room_needed(
    missing: Sequence[Part], live: Path, folder: Path
) -> list[tuple[Path, int]]:
    """How many bytes an update needs, for each place that it writes to.

    The parts are kept until the end, and beside them lies what they are unpacked to. Blocks
    are larger than files, so a tenth more is counted, and 20 MB for all the rest.
    """
    here = 0
    for part in missing:
        for name in (part.file, f"{part.file}.part"):
            with contextlib.suppress(OSError):
                here += (folder / name).stat().st_size
    load = max(sum(part.size for part in missing) - here, 0)
    unpacked = int(sum(part.unpacked for part in missing) * 1.1) + 20_000_000
    kept = next(place for place in (folder, *folder.parents) if place.exists())
    tools = live.parent
    if kept.stat().st_dev == tools.stat().st_dev:
        return [(tools, load + unpacked)]
    return [(kept, load), (tools, unpacked)]


def _clone(live: Path, new: Path) -> bool:
    """Whether the disk made new a copy of live in one step. That of a Mac can, and it needs
    many times as long for a second name of every file."""
    if sys.platform != "darwin":
        return False
    libc = ctypes.CDLL(ctypes.util.find_library("c") or None, use_errno=True)
    return bool(libc.clonefile(os.fsencode(live), os.fsencode(new), 0) == 0)


def second_name(live: Path, new: Path, look: Callable[[], None] = lambda: None) -> None:
    """Make new a second environment with the files of live. look is called before each folder
    and may raise to end it.

    uv never writes into a file that is there: it takes the name away and gives it to a new
    file. So the packages are shared where the disk cannot clone them. What is changed in
    place, the scripts and the files beside the packages, is copied. The compiled files of
    single modules stay behind, because uv does not remove them with a module: Python would
    take the old one for the new module when both have the same size and second.
    """
    look()
    new.parent.mkdir(parents=True, exist_ok=True)
    if _clone(live, new):
        for compiled in new.glob("lib/python*/site-packages/__pycache__"):
            shutil.rmtree(compiled)
        return

    def without_packages(folder: str, _names: list[str]) -> list[str]:
        look()
        return ["lib"] if Path(folder) == live else []

    def without_compiled(folder: str, _names: list[str]) -> list[str]:
        look()
        return ["__pycache__"] if Path(folder).name == "site-packages" else []

    shutil.copytree(live, new, symlinks=True, ignore=without_packages)
    shutil.copytree(
        live / "lib",
        new / "lib",
        symlinks=True,
        ignore=without_compiled,
        copy_function=_link,
    )


def _link(source: str, target: str) -> None:
    try:
        os.link(source, target)
    except OSError:  # a disk that knows no second names
        shutil.copy2(source, target)


def sync_command(uv: str, new: Path, folder: Path, parts: Sequence[Part]) -> list[str]:
    """The uv command that makes the packages in new exactly these parts, from the folder."""
    wanted = new / "onex-parts.txt"
    wanted.write_text(
        "".join(f"{part.name}=={part.version}\n" for part in parts), encoding="utf-8"
    )
    return [
        *(uv, "pip", "sync", "--python", str(new / "bin" / "python")),
        *("--no-config", "--offline", "--no-index", "--find-links", str(folder)),
        *("--no-build", str(wanted)),
    ]


def own_settings(environment: Mapping[str, str], aside: Path) -> dict[str, str]:
    """The variables for that command: of a person's own settings of uv only those about
    Python count here, and its cache is in the folder that is removed at the end."""
    kept = {
        name: value
        for name, value in environment.items()
        if not name.startswith("UV_") or name.startswith("UV_PYTHON")
    }
    return {**kept, "UV_CACHE_DIR": str(aside / "cache")}


def own_way_of_loading(environment: Mapping[str, str], home: Path) -> bool:
    """Whether this computer tells uv where packages come from, as a company may do it, or
    which certificates count. Then the addresses of the list are not the ones to use."""
    names = {f"UV_{key.upper().replace('-', '_')}" for key in _OWN_WAY}
    if any(environment.get(name) for name in names):
        return True
    settings = Path(environment.get("XDG_CONFIG_HOME") or home / ".config")
    places = [settings / "uv" / "uv.toml", Path("/etc/uv/uv.toml")]
    if environment.get("UV_CONFIG_FILE"):
        places = [Path(environment["UV_CONFIG_FILE"])]
    for place in places:
        try:
            told = tomllib.loads(place.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if any(told.get(key) or told.get("pip", {}).get(key) for key in _OWN_WAY):
            return True
    return False


def _commands_in(receipt: Mapping[str, Any]) -> Path | None:
    """The folder that the commands of the installed onex are in."""
    known = receipt.get("entrypoints")
    return Path(known[0]["install-path"]).parent if known else None


def _commands(new: Path, name: str, version: str, python: str) -> list[str]:
    """The commands that this version of onex brings, by its own package."""
    package = f"{name.replace('-', '_')}-{version}.dist-info"
    place = (
        new / "lib" / f"python{python}" / "site-packages" / package / "entry_points.txt"
    )
    commands, ours = [], False
    for line in place.read_text(encoding="utf-8").splitlines():
        if line.startswith("["):
            ours = line.strip() == "[console_scripts]"
        elif ours and "=" in line:
            commands.append(line.partition("=")[0].strip())
    return commands


def record(new: Path, live: Path, name: str, version: str, python: str) -> None:
    """Write what uv records for a tool, so that uv knows the new one as it knew the old."""
    before = tomllib.loads((live / _RECEIPT).read_text(encoding="utf-8"))["tool"]
    known = before["entrypoints"]
    folder = Path(known[0]["install-path"]).parent
    origin = f', from = "{name}"' if any("from" in one for one in known) else ""
    entries = "".join(
        f"    {{ name = {json.dumps(command)}, install-path = {json.dumps(str(folder / command))}"
        f"{origin} }},\n"
        for command in _commands(new, name, version, python)
    )
    (new / _RECEIPT).write_text(
        "[tool]\n"
        f'requirements = [{{ name = "{name}", specifier = "=={version}" }}]\n'
        f'python = "{python}"\n'
        f"entrypoints = [\n{entries}]\n\n"
        "[tool.options]\nno-build = true\n",
        encoding="utf-8",
    )
    with contextlib.suppress(OSError):
        (new / "onex-parts.txt").unlink()
