# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the source tree for the command topics something outside a node names (OMN-28118).

The contract-surface check is pure; this is the file reading it needs, over the working directory.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator, Mapping
from pathlib import Path

import yaml

_NODE_PATH = re.compile(r"^src/omnimarket/nodes/(?P<node>[^/]+)/")
_CALLER_ROOTS = ("src", "scripts", ".github")
_CALLER_SUFFIXES = frozenset(
    {".py", ".sh", ".yaml", ".yml", ".toml", ".json", ".service", ".timer", ".plist"}
)
# Directories and file names that list topics without sending to them.
_NOT_CALLER_DIRS = frozenset({"tests", "__pycache__"})
_NOT_CALLER_TREES = ("scripts/ci", "scripts/validation")
_NOT_CALLER_NAMES = (
    "baseline",
    "golden_chain",
    "seam_policy",
    "seams.",
    ".example.",
)
# In another node's contract only these keys send to a topic; grants, consumers and terminal lists do not.
_SENDING_KEY = re.compile(r"publish|command_topic|request_topic|steps")


def _sent_strings(value: object, sending: bool = False) -> Iterator[str]:
    if isinstance(value, dict):
        for key, child in value.items():
            yield from _sent_strings(
                child, sending or bool(_SENDING_KEY.search(str(key)))
            )
    elif isinstance(value, list):
        for child in value:
            yield from _sent_strings(child, sending)
    elif sending and isinstance(value, str):
        yield value


def _caller_files() -> Iterator[Path]:
    """The tracked-source files that may name a caller: root workflow files and the source roots."""
    yield from Path().glob("*.y*ml")
    for root in _CALLER_ROOTS:
        for directory, subdirs, names in os.walk(root):
            subdirs[:] = [
                d
                for d in subdirs
                if d not in _NOT_CALLER_DIRS
                and (Path(directory) / d).as_posix() not in _NOT_CALLER_TREES
            ]
            for name in names:
                path = Path(directory) / name
                if path.suffix in _CALLER_SUFFIXES and not any(
                    part in name for part in _NOT_CALLER_NAMES
                ):
                    yield path


def named_topics(wanted: Mapping[str, tuple[str, ...]]) -> dict[str, frozenset[str]]:
    """For each node, which of its command topics something outside its own directory names (OMN-28118)."""
    found: dict[str, set[str]] = {node: set() for node in wanted}
    topics = {t for own in wanted.values() for t in own}
    if not topics:
        return {node: frozenset() for node in wanted}
    any_topic = re.compile(
        rf"(?<![\w.-])(?:{'|'.join(map(re.escape, sorted(topics)))})(?![\w-])"
    )
    for path in _caller_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        named = set(any_topic.findall(text))
        if not named:
            continue
        match = _NODE_PATH.match(path.as_posix())
        owner = match.group("node") if match else ""
        if owner and path.name == "contract.yaml":
            named &= set(_sent_strings(yaml.safe_load(text)))
        for node, own in wanted.items():
            if node != owner:
                found[node].update(named.intersection(own))
    return {node: frozenset(names) for node, names in found.items()}
