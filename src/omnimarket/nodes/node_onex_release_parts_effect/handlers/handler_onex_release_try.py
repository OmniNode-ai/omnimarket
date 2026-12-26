# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Try a release of onex on the release runner before anything is published (OMN-26620 AC238).

A server on this computer says about onex what PyPI will say after the upload, with the
new wheel as its file. Each run has an empty home of its own, a clean environment and a
time limit:

1. ``install.sh`` installs the new onex.
2. uv installs it from the files of its list alone, with no index, as onex does by the list.
3. The release before, installed from the index, brings the new one with ``onex update``.

After each, ``onex --version`` must name the new version. Anything else is a refusal that
shows what onex and uv said, so nothing is released.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import shutil
import tempfile
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from packaging.version import InvalidVersion, Version

from omnimarket.config.service_endpoints import service_endpoint_url
from omnimarket.handlers.adapter_terminal_environment import terminal_environment
from omnimarket.handlers.exact_parts import this_system
from omnimarket.nodes.node_onex_release_parts_effect.handlers.empty_home import Home
from omnimarket.nodes.node_onex_release_parts_effect.handlers.release_parts_common import (
    BOUNDS,
    PACKAGE,
    PYTHON,
    ReleaseRefusedError,
    fetch,
    get_json,
)
from omnimarket.nodes.node_onex_release_parts_effect.handlers.stand_in_index import (
    as_pypi,
)
from omnimarket.nodes.node_onex_release_parts_effect.models.model_onex_release_parts import (
    ModelOnexReleaseTryRequest,
    ModelOnexReleaseTryResult,
)

_LOG = logging.getLogger(__name__)
#: An installer that reads the list carries the reader, which names the file.
READS_THE_LIST = "extra_metadata/parts.json"


def _brought_list(wheel: bytes) -> dict[str, Any] | None:
    """The list in a wheel of onex, or None when it brings none."""
    with zipfile.ZipFile(io.BytesIO(wheel)) as archive:
        for name in archive.namelist():
            if name.endswith(f".dist-info/{READS_THE_LIST}"):
                told: dict[str, Any] = json.loads(archive.read(name))
                return told if told.get("format") == 1 else None
    return None


def _install_by_script(home: Home, dist: Path, index_url: str, version: str) -> None:
    script = dist / "install.sh"
    env = {"ONEX_INSTALL_INDEX_URL": index_url}
    what = "install.sh"
    index_env = home.index_env
    # An installer that reads the list must be left to load by it: any setting of uv's
    # own would make it take the index for a company's and pass the list over.
    if READS_THE_LIST in script.read_text():
        what = "install.sh, which installs by the list,"
        home.index_env = {}
    else:
        env["ONEX_INSTALL_FIND_LINKS"] = str(dist)
    said = home.run(what, "/bin/bash", str(script), "-y", "--no-modify-path", env=env)
    home.index_env = index_env
    home.names("install.sh", version, said)


def _install_by_list(
    home: Home,
    wheel: Path,
    told: dict[str, Any],
    version: str,
    parts_folder: Path | None,
) -> None:
    """The listed files and the new wheel, and no index: a file that lacks fails here."""
    system = this_system()[0]
    folder = home.path / "parts"
    folder.mkdir()
    try:
        rows = [told["files"][n] for n in told["systems"][system]["files"]]
        for name, part_version, address, size, sha256, _ in rows:
            loaded = (parts_folder or folder) / address.rpartition("/")[2]
            if parts_folder and loaded.is_file():
                shutil.copy(loaded, folder / loaded.name)
            fetch(f"{name} {part_version}", address, size, sha256, folder)
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise ReleaseRefusedError(
            f"The list of the new onex cannot be read: {error!r}."
        ) from error
    shutil.copy(wheel, folder / wheel.name)
    uv = str(home.path / "path/uv")
    if "No interpreter" in home.run(
        "uv python find", uv, "python", "find", PYTHON, check=False
    ):
        home.run("uv python install", uv, "python", "install", PYTHON)
    home.index_env = {}
    said = home.run(
        "the install by the list",
        uv,
        "tool",
        "install",
        "--python",
        PYTHON,
        "--no-build",
        "--no-config",
        "--offline",
        "--no-index",
        "--find-links",
        str(folder),
        f"{PACKAGE}=={version}",
    )
    home.names("the install by the list", version, said)


def _release_before(index_url: str, version: str) -> tuple[str, bytes]:
    """The newest release below the new one that is not withdrawn, and its wheel."""
    releases = get_json(f"{index_url}/{PACKAGE}/json")["releases"]
    older: dict[Version, dict[str, Any]] = {}
    for number, files in releases.items():
        try:
            found = Version(number)
        except InvalidVersion:
            continue
        wheels = [
            file
            for file in files
            if file["packagetype"] == "bdist_wheel" and not file["yanked"]
        ]
        if wheels and found < Version(version) and not found.is_prerelease:
            older[found] = wheels[0]
    if not older:
        raise ReleaseRefusedError(
            f"The index has no release of {PACKAGE} before {version}."
        )
    newest = max(older)
    file = older[newest]
    with urllib.request.urlopen(file["url"], timeout=BOUNDS["file_seconds"]) as answer:
        content: bytes = answer.read()
    if hashlib.sha256(content).hexdigest() != file["digests"]["sha256"]:
        raise ReleaseRefusedError(f"The wheel of {PACKAGE} {newest} arrived damaged.")
    return str(newest), content


def _update_the_one_before(
    home: Home,
    dist: Path,
    index_url: str,
    server: str,
    version: str,
    tell: Callable[[str], None],
) -> None:
    before, content = _release_before(index_url, version)
    tell(f"The release before is {before}.")
    uv = str(home.path / "path/uv")
    home.run(
        f"the install of onex {before}",
        uv,
        "tool",
        "install",
        "--python",
        PYTHON,
        "--no-build",
        f"{PACKAGE}=={before}",
    )
    home.names(f"the install of onex {before}", before)
    onex = str(home.path / ".local/bin/onex")
    update = [onex, "update", "--yes", "--index-url", server]
    # An onex that reads no lists asks uv, which cannot know an unpublished release.
    if _brought_list(content) is None:
        update += ["--find-links", str(dist)]
    said = home.run(f"onex update of {before}", *update)
    home.names(f"onex update of {before}", version, said)


def _try_release(
    request: ModelOnexReleaseTryRequest, work: Path, tell: Callable[[str], None]
) -> None:
    dist = request.dist.resolve()
    wheels = sorted(dist.glob("omninode_onex-*.whl"))
    if len(wheels) != 1 or not (dist / "install.sh").is_file():
        raise ReleaseRefusedError(
            f"{dist} does not hold one wheel of onex and install.sh."
        )
    wheel = wheels[0]
    version = wheel.name.split("-")[1]
    told = _brought_list(wheel.read_bytes())
    if told is None:
        raise ReleaseRefusedError(f"{wheel.name} brings no list of its parts.")
    uv = shutil.which("uv")
    if uv is None:
        raise ReleaseRefusedError("uv is not on PATH.")
    index_url = request.index_url.rstrip("/")
    pypi = index_url == f"{service_endpoint_url('pypi.base_url')}/pypi"

    def home(name: str) -> Home:
        return Home(work, name, uv, pypi, index_url, request.time_limit, tell)

    with as_pypi(wheel, version) as server:
        _install_by_script(home("home-install"), dist, server, version)
        _install_by_list(home("home-list"), wheel, told, version, request.parts_folder)
        _update_the_one_before(
            home("home-update"), dist, index_url, server, version, tell
        )


class HandlerOnexReleaseTry:
    """Installs the new onex and updates the release before to it, or refuses."""

    def handle(
        self,
        request: ModelOnexReleaseTryRequest,
        tell: Callable[[str], None] = _LOG.info,
    ) -> ModelOnexReleaseTryResult:
        if request.work:
            work = request.work.resolve()
            work.mkdir(parents=True, exist_ok=True)
        else:
            work = Path(tempfile.mkdtemp(dir=terminal_environment().get("RUNNER_TEMP")))
        try:
            _try_release(request, work, tell)
        finally:
            if not request.work:
                shutil.rmtree(work, ignore_errors=True)
        return ModelOnexReleaseTryResult(
            text="The release can be installed, and the one before can update to it."
        )
