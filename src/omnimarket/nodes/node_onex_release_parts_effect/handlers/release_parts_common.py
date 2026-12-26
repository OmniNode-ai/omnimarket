# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What writing, checking and trying a release of onex share (OMN-26620 AC238).

One reading of the index, one way to load a file and check it, and one kind of refusal,
so the try loads the listed files exactly as the writing did.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import tomllib
import urllib.request
from pathlib import Path
from typing import Any, NamedTuple

from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
)

#: The Python that onex is installed under.
PYTHON = "3.12"
PACKAGE = "omninode-onex"
#: The bounds of the release run, from the contract of this node.
BOUNDS: dict[str, int] = packaged_contract_value(
    "omnimarket.nodes.node_onex_release_parts_effect", "release_bounds"
)


class System(NamedTuple):
    """One kind of computer that onex has a list for, at the oldest version of it."""

    oldest: str
    #: What uv calls it.
    platform: str
    sys_platform: str
    platform_system: str
    machine: str
    release: str


SYSTEMS = {
    "macos-arm64": System(
        "11.0", "aarch64-apple-darwin", "darwin", "Darwin", "arm64", "20.0.0"
    ),
    "linux-x86_64": System(
        "2.28", "x86_64-manylinux_2_28", "linux", "Linux", "x86_64", "4.18.0"
    ),
    "linux-arm64": System(
        "2.28", "aarch64-manylinux_2_28", "linux", "Linux", "aarch64", "4.18.0"
    ),
}


class ReleaseRefusedError(Exception):
    """Why nothing is released, as one sentence."""


def one_line(text: str) -> str:
    """The text without line breaks, for a refusal that is one sentence."""
    return " ".join(text.split())


def project_of(package_dir: Path) -> dict[str, Any]:
    """The ``[project]`` table of the package."""
    with (package_dir / "pyproject.toml").open("rb") as stream:
        project: dict[str, Any] = tomllib.load(stream)["project"]
    return project


def get_json(url: str) -> dict[str, Any]:
    """One page of the package index."""
    try:
        with urllib.request.urlopen(url, timeout=BOUNDS["page_seconds"]) as answer:
            told: dict[str, Any] = json.load(answer)
    except (OSError, http.client.HTTPException, ValueError) as error:
        raise ReleaseRefusedError(
            f"The index page {url} could not be read: {error}."
        ) from error
    return told


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def is_the_file(path: Path, size: int, sha256: str) -> bool:
    """Whether the file is there, whole, and the one the index describes."""
    return path.is_file() and path.stat().st_size == size and _sha256(path) == sha256


def fetch(who: str, address: str, size: int, sha256: str, folder: Path) -> Path:
    """Have one file in the folder, whole and checked against what the index says."""
    filename = address.rpartition("/")[2]
    if not address.startswith(("https://", "http://")) or not filename.endswith(".whl"):
        raise ReleaseRefusedError(
            f"{who} has an address that onex cannot load: {address}."
        )
    ready = folder / filename
    if is_the_file(ready, size, sha256):
        return ready
    half = folder / f"{filename}.part"
    seen = ""
    for _ in range(BOUNDS["file_attempts"]):
        try:
            with (
                urllib.request.urlopen(
                    address, timeout=BOUNDS["file_seconds"]
                ) as answer,
                half.open("wb") as stream,
            ):
                there = 0
                while there <= size and (piece := answer.read(BOUNDS["piece_bytes"])):
                    there += len(piece)
                    stream.write(piece)
        except (OSError, http.client.HTTPException) as error:
            seen = f"could not be loaded ({error})"
            continue
        if is_the_file(half, size, sha256):
            half.replace(ready)
            return ready
        seen = "has another size or sha256 than the index says"
    half.unlink(missing_ok=True)
    raise ReleaseRefusedError(f"{who}: the file {filename} {seen}.")
