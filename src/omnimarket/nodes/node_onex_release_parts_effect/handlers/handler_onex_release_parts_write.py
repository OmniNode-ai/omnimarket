# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Write the exact list of the parts of one onex release (OMN-26620 AC238).

onex installs and updates by this list without choosing anything, so a wrong list would
break every computer at once. For each kind of computer uv chooses the versions, the
package index says where each file is, and every file is loaded and opened before one line
is written. Anything wrong or missing ends the release with one sentence that names the
part, and the placeholder stays.

What the window of /update shows as new comes from the release notes of this version.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import zipfile
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from email.parser import Parser
from pathlib import Path
from typing import Any, NamedTuple

import yaml
from packaging.markers import UndefinedComparison, UndefinedEnvironmentName
from packaging.requirements import Requirement
from packaging.tags import Tag, compatible_tags, cpython_tags, mac_platforms
from packaging.utils import (
    InvalidWheelFilename,
    canonicalize_name,
    parse_wheel_filename,
)
from packaging.version import InvalidVersion, Version

from omnimarket.handlers.adapter_terminal_environment import terminal_environment
from omnimarket.nodes.node_onex_release_parts_effect.handlers.release_parts_common import (
    BOUNDS,
    PYTHON,
    SYSTEMS,
    ReleaseRefusedError,
    System,
    fetch,
    get_json,
    one_line,
    project_of,
)
from omnimarket.nodes.node_onex_release_parts_effect.models.model_onex_release_parts import (
    ModelOnexPartsWriteRequest,
    ModelOnexPartsWriteResult,
)


class File(NamedTuple):
    """One file of the index, as the index describes it."""

    name: str
    version: str
    filename: str
    address: str
    size: int
    sha256: str
    withdrawn: bool


class Opened(NamedTuple):
    """What the loaded file itself says."""

    requires: tuple[Requirement, ...]
    unpacked: int


def platforms(system: System) -> list[str]:
    """The platform tags of the oldest supported version, the best first, as pip orders them."""
    if system.sys_platform == "darwin":
        major, minor = (int(number) for number in system.oldest.split("."))
        return list(mac_platforms((major, minor), system.machine))
    newest = int(system.oldest.split(".")[1])
    # PEP 600: the older names of three versions; aarch64 starts at 2.17.
    older = {17: "manylinux2014", 12: "manylinux2010", 5: "manylinux1"}
    last = 5 if system.machine == "x86_64" else 17
    found = []
    for number in range(newest, last - 1, -1):
        found.append(f"manylinux_2_{number}_{system.machine}")
        if number in older:
            found.append(f"{older[number]}_{system.machine}")
    return [*found, f"linux_{system.machine}"]


def ranks(system: System) -> dict[Tag, int]:
    """Every tag that runs on the system; the smaller the number, the better."""
    version = (3, 12)
    ours = platforms(system)
    tags = [
        *cpython_tags(version, abis=["cp312"], platforms=ours),
        *compatible_tags(version, interpreter="cp312", platforms=ours),
    ]
    return {tag: number for number, tag in enumerate(tags)}


def chosen_versions(
    uv: str, system_name: str, dependencies: Sequence[str], simple_url: str
) -> dict[str, str]:
    """What uv chooses for one system, from the index alone and from wheels alone."""
    system = SYSTEMS[system_name]
    # Where uv is told to look by the machine that releases must not count.
    env = {
        key: value
        for key, value in terminal_environment().items()
        if not (key.startswith("UV_") and ("INDEX" in key or "FIND_LINKS" in key))
    }
    if system.sys_platform == "darwin":
        env["MACOSX_DEPLOYMENT_TARGET"] = system.oldest
    with tempfile.TemporaryDirectory() as folder:
        (Path(folder) / "in.txt").write_text("\n".join(dependencies) + "\n")
        run = subprocess.run(
            [
                uv,
                "pip",
                "compile",
                "in.txt",
                "--python-version",
                PYTHON,
                "--python-platform",
                system.platform,
                "--no-build",
                "--no-header",
                "--no-annotate",
                "--no-config",
                "--default-index",
                simple_url,
            ],
            cwd=folder,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=BOUNDS["choice_seconds"],
        )
    if run.returncode != 0:
        raise ReleaseRefusedError(
            f"uv found no set of parts for {system_name}: {one_line(run.stderr)}"
        )
    found: dict[str, str] = {}
    for line in run.stdout.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        name, equals, version = line.strip().partition("==")
        if not equals:
            raise ReleaseRefusedError(
                f"uv chose {line.strip()} without an exact version."
            )
        found[canonicalize_name(name)] = version
    return found


def best_file(name: str, version: str, page: dict[str, Any], system_name: str) -> File:
    """The wheel that a computer with the oldest supported system would take."""
    order = ranks(SYSTEMS[system_name])
    best: tuple[int, int, File] | None = None
    for told in page["urls"]:
        if told["packagetype"] != "bdist_wheel":
            continue
        try:
            _, _, build, tags = parse_wheel_filename(told["filename"])
        except (InvalidWheelFilename, InvalidVersion):
            continue
        rank = min((order[tag] for tag in tags if tag in order), default=None)
        if rank is None:
            continue
        file = File(
            name,
            version,
            told["filename"],
            told["url"],
            int(told["size"]),
            told["digests"]["sha256"],
            bool(told["yanked"]),
        )
        newer = -(build[0] if build else 0)
        if best is None or (rank, newer) < best[:2]:
            best = (rank, newer, file)
    if best is None:
        raise ReleaseRefusedError(
            f"{name} {version} has no wheel for the oldest {system_name} "
            f"that onex supports ({SYSTEMS[system_name].oldest})."
        )
    if best[2].withdrawn:
        raise ReleaseRefusedError(f"{name} {version} was withdrawn from the index.")
    return best[2]


def open_wheel(path: Path, file: File) -> Opened:
    """The file must open, be the wheel its name says, and say what it needs."""
    who = f"{file.name} {file.version}"
    try:
        named, version, _, _ = parse_wheel_filename(file.filename)
        with zipfile.ZipFile(path) as archive:
            if broken := archive.testzip():
                raise ReleaseRefusedError(
                    f"{who}: {broken} in {file.filename} is damaged."
                )
            (metadata,) = (
                item
                for item in archive.namelist()
                if item.count("/") == 1 and item.endswith(".dist-info/METADATA")
            )
            told: Message = Parser().parsestr(archive.read(metadata).decode())
            unpacked = sum(item.file_size for item in archive.infolist())
        said = (canonicalize_name(told["Name"]), Version(told["Version"]))
        requires = tuple(
            Requirement(item) for item in told.get_all("Requires-Dist") or []
        )
    except (zipfile.BadZipFile, ValueError, KeyError, TypeError) as error:
        raise ReleaseRefusedError(
            f"{who}: {file.filename} cannot be opened as a wheel ({error})."
        ) from error
    wanted = (file.name, Version(file.version))
    if said != wanted or (named, version) != wanted:
        raise ReleaseRefusedError(
            f"{who}: {file.filename} holds {said[0]} {said[1]} instead."
        )
    return Opened(requires, unpacked)


def environment(system: System) -> dict[str, str]:
    """What a marker sees on this system, with the Python that uv was asked about."""
    return {
        "implementation_name": "cpython",
        "implementation_version": f"{PYTHON}.0",
        "os_name": "posix",
        "platform_machine": system.machine,
        "platform_python_implementation": "CPython",
        "platform_release": system.release,
        "platform_system": system.platform_system,
        "platform_version": "",
        "python_full_version": f"{PYTHON}.0",
        "python_version": PYTHON,
        "sys_platform": system.sys_platform,
    }


def _applies(requirement: Requirement, system: System, extras: Iterable[str]) -> bool:
    if requirement.marker is None:
        return True
    return any(
        requirement.marker.evaluate({**environment(system), "extra": extra})
        for extra in ("", *extras)
    )


def check_closure(
    system_name: str,
    dependencies: Sequence[str],
    parts: dict[str, tuple[File, Opened]],
) -> None:
    """Every need of every part is met by the list, and no part is there for nothing."""
    system = SYSTEMS[system_name]
    asked: dict[str, set[str]] = {}
    open_needs: list[tuple[str, Requirement, tuple[str, ...]]] = [
        ("onex", Requirement(item), ()) for item in dependencies
    ]
    while open_needs:
        who, requirement, extras = open_needs.pop()
        try:
            if not _applies(requirement, system, extras):
                continue
        except (UndefinedComparison, UndefinedEnvironmentName) as error:
            raise ReleaseRefusedError(
                f"{who} needs {requirement}, whose marker cannot be read."
            ) from error
        name = canonicalize_name(requirement.name)
        if name not in parts:
            raise ReleaseRefusedError(
                f"{who} needs {name} on {system_name}, and the list does not bring it."
            )
        version = parts[name][0].version
        if requirement.url or not requirement.specifier.contains(
            version, prereleases=True
        ):
            raise ReleaseRefusedError(
                f"{who} needs {requirement.name}{requirement.specifier} on "
                f"{system_name}, and the list brings {name} {version}."
            )
        wanted = {canonicalize_name(extra) for extra in requirement.extras}
        if name in asked and wanted <= asked[name]:
            continue
        asked.setdefault(name, set()).update(wanted)
        open_needs += [
            (f"{name} {version}", item, tuple(asked[name]))
            for item in parts[name][1].requires
        ]
    if unneeded := sorted(set(parts) - set(asked)):
        raise ReleaseRefusedError(
            f"Nothing needs {', '.join(unneeded)} on {system_name}, "
            "and the list would install it."
        )


def news_of(version: str, notes: Path) -> list[str]:
    """The short lines about this version in the release notes."""
    for entry in yaml.safe_load(notes.read_text(encoding="utf-8"))["changelog"]:
        if entry["version"] == version and entry.get("news"):
            return [str(line) for line in entry["news"]]
    raise ReleaseRefusedError(
        f"The release notes of onex {version} have no news for the window of /update."
    )


def _write(package_dir: Path, folder: Path, index_url: str, notes: Path) -> str:
    """Choose, load, check and only then write; the text says what was listed."""
    uv = shutil.which("uv")
    if uv is None:
        raise ReleaseRefusedError("uv is not on PATH.")
    index_url = index_url.rstrip("/")
    simple_url = f"{index_url.removesuffix('/pypi')}/simple"
    project = project_of(package_dir)
    news = news_of(project["version"], notes)
    dependencies = [str(item) for item in project["dependencies"]]
    chosen = {
        system: chosen_versions(uv, system, dependencies, simple_url)
        for system in SYSTEMS
    }
    releases = sorted({pair for found in chosen.values() for pair in found.items()})
    with ThreadPoolExecutor(BOUNDS["loading_hands"]) as hands:
        pages = dict(
            zip(
                releases,
                hands.map(
                    lambda pair: get_json(f"{index_url}/{pair[0]}/{pair[1]}/json"),
                    releases,
                ),
                strict=True,
            )
        )
        picked = {
            system: {
                name: best_file(name, version, pages[name, version], system)
                for name, version in found.items()
            }
            for system, found in chosen.items()
        }
        files = sorted({file for found in picked.values() for file in found.values()})
        folder.mkdir(parents=True, exist_ok=True)
        opened = dict(
            zip(
                files,
                hands.map(
                    lambda file: open_wheel(
                        fetch(
                            f"{file.name} {file.version}",
                            file.address,
                            file.size,
                            file.sha256,
                            folder,
                        ),
                        file,
                    ),
                    files,
                ),
                strict=True,
            )
        )
    for system, found in picked.items():
        check_closure(
            system,
            dependencies,
            {name: (file, opened[file]) for name, file in found.items()},
        )
    number = {file: place for place, file in enumerate(files)}
    text = json.dumps(
        {
            "format": 1,
            "onex": project["version"],
            "python": PYTHON,
            "news": news,
            "files": [
                [
                    file.name,
                    file.version,
                    file.address,
                    file.size,
                    file.sha256,
                    opened[file].unpacked,
                ]
                for file in files
            ],
            "systems": {
                system: {
                    "oldest": SYSTEMS[system].oldest,
                    "files": sorted(number[file] for file in found.values()),
                }
                for system, found in picked.items()
            },
        },
        separators=(",", ":"),
    )
    half = package_dir / "parts.json.half"
    half.write_text(text)
    half.replace(package_dir / "parts.json")
    lines = [
        f"{system}: {len(found)} parts, "
        f"{sum(file.size for file in found.values()) / 1e6:.1f} MB"
        for system, found in picked.items()
    ]
    everything = sum(file.size for file in files) / 1e6
    return "\n".join([*lines, f"{len(files)} files, {everything:.1f} MB in all"])


class HandlerOnexReleasePartsWrite:
    """Writes the list of the parts, or refuses the release."""

    def handle(self, request: ModelOnexPartsWriteRequest) -> ModelOnexPartsWriteResult:
        return ModelOnexPartsWriteResult(
            text=_write(
                request.package_dir, request.folder, request.index_url, request.notes
            )
        )
