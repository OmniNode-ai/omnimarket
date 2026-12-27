# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Strict field reads of one GitHub pull request response."""

from __future__ import annotations

import re

FULL_SHA = re.compile(r"^[0-9a-f]{40}$")


class GithubPrStateParseError(ValueError):
    """A pull request response did not carry a field the fact needs."""


def require(mapping: object, key: str, context: str) -> object:
    if not isinstance(mapping, dict) or key not in mapping:
        raise GithubPrStateParseError(f"{context} has no {key!r}")
    return mapping[key]


def require_str(mapping: object, key: str, context: str) -> str:
    value = require(mapping, key, context)
    if not isinstance(value, str) or not value:
        raise GithubPrStateParseError(f"{context}.{key} is not a non-empty string")
    return value


def require_bool(mapping: object, key: str, context: str) -> bool:
    value = require(mapping, key, context)
    if not isinstance(value, bool):
        raise GithubPrStateParseError(f"{context}.{key} is not a boolean")
    return value


def optional_str(mapping: dict[str, object], key: str) -> str | None:
    value = mapping.get(key)
    return value if isinstance(value, str) and value else None


def head_sha(value: str, context: str) -> str:
    if not FULL_SHA.match(value):
        raise GithubPrStateParseError(f"{context} head is not a full sha")
    return value


def base_sha(base: object, key: str = "sha") -> str | None:
    """A missing or malformed target revision cannot authorize a mutation."""
    value = base.get(key) if isinstance(base, dict) else None
    return value if isinstance(value, str) and FULL_SHA.fullmatch(value) else None


def same_repository(head: object, base: object) -> bool | None:
    """True or False when both sides name their repository, else None."""
    names: list[str] = []
    for side in (head, base):
        repo = side.get("repo") if isinstance(side, dict) else None
        name = repo.get("full_name") if isinstance(repo, dict) else None
        if not isinstance(name, str) or not name:
            return None
        names.append(name.casefold())
    return names[0] == names[1]


def label_names(nodes: object, context: str) -> tuple[str, ...]:
    if not isinstance(nodes, list):
        raise GithubPrStateParseError(f"{context} labels is not a list")
    names: list[str] = []
    for node in nodes:
        names.append(require_str(node, "name", f"{context} label"))
    return tuple(names)


def merge_state_status(pr: object) -> str | None:
    """The GraphQL mergeStateStatus in the REST mergeable_state's lower case."""
    value = pr.get("mergeStateStatus") if isinstance(pr, dict) else None
    return value.lower() if isinstance(value, str) else None
