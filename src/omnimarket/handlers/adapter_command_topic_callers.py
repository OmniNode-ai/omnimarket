# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the source tree for the command topics something outside a node names (OMN-28118).

The contract-surface check is pure; this is the file reading it needs, from the same snapshot as the consumer.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path

import yaml

from omnimarket.handlers.adapter_registered_command_callers import registered_commands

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


def _is_caller(path: Path) -> bool:
    if len(path.parts) == 1:
        return path.match("*.y*ml")
    return (
        path.parts[0] in _CALLER_ROOTS
        and path.suffix in _CALLER_SUFFIXES
        and not _NOT_CALLER_DIRS.intersection(path.parent.parts)
        and not any(path.is_relative_to(tree) for tree in _NOT_CALLER_TREES)
        and not any(part in path.name for part in _NOT_CALLER_NAMES)
    )


def _caller_files() -> Iterator[Path]:
    yield from Path().glob("*.y*ml")
    for root in _CALLER_ROOTS:
        for directory, _, names in os.walk(root):
            for name in names:
                path = Path(directory) / name
                if _is_caller(path):
                    yield path


def _sources(
    topics: set[str], git: Callable[..., str] | None, staged: bool
) -> Iterator[tuple[Path, str]]:
    """Search all eligible publishers, including those outside this change batch."""
    if git is None:
        for path in _caller_files():
            yield path, path.read_text(encoding="utf-8", errors="replace")
        return
    patterns = [arg for topic in sorted(topics) for arg in ("-e", topic)]
    revision = [] if staged else ["HEAD"]
    flags = ["--cached"] if staged else []
    paths = git(
        "grep",
        "-F",
        "-l",
        "-z",
        *flags,
        *patterns,
        *revision,
        "--",
        *_CALLER_ROOTS,
        ":(top,glob)*.y*ml",
    )
    for raw_path in paths.split("\0"):
        if not raw_path:
            continue
        path = Path(raw_path if staged else raw_path.removeprefix("HEAD:"))
        if _is_caller(path):
            yield path, git("show", f"{'' if staged else 'HEAD'}:{path}")


def named_topics(
    wanted: Mapping[str, tuple[str, ...]],
    *,
    git: Callable[..., str] | None = None,
    staged: bool = False,
) -> dict[str, frozenset[str]]:
    """For each node, which of its command topics something outside its own directory names (OMN-28118)."""
    found: dict[str, set[str]] = {node: set() for node in wanted}
    topics = {t for own in wanted.values() for t in own}
    if not topics:
        return {node: frozenset() for node in wanted}
    any_topic = re.compile(
        rf"(?<![\w.-])(?:{'|'.join(map(re.escape, sorted(topics)))})(?![\w-])"
    )
    for path, text in _sources(topics, git, staged):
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
    missing = {node: set(own) - found[node] for node, own in wanted.items()}
    unresolved = {node: values for node, values in missing.items() if values}
    if unresolved:

        def read(name: str) -> str:
            if git is None:
                return Path(name).read_text(encoding="utf-8")
            return git("show", f"{'' if staged else 'HEAD'}:{name}")

        for node, topic in registered_commands(unresolved, read).items():
            found[node].add(topic)
    return {node: frozenset(names) for node, names in found.items()}
