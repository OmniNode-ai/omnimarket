# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Refuse private values in what a change adds to this public repository (OMN-27154).

RULING 2026-12-13T00:01:19Z: factory and lab-tooling work moves into omnimarket as marketplace
workflows like everything else, so a node is no longer refused for its name. RULING
2026-12-11T22:33:08Z: settings are read only through the injected settings store.

What the check still protects is the private value, in any file and any node: a lab host name,
a private network address, an account name, a credential, a private repository name, and, in
a node package, a setting read from the process environment instead of the settings store. The
check judges only what the change adds against its base, so it keeps no baseline file.

Patterns that name private values are built by join so this module does not carry them itself.
"""

from __future__ import annotations

import re

from omnimarket.nodes.node_public_boundary_check_compute.models.model_public_boundary import (
    ModelBoundaryRequest,
    ModelBoundaryResult,
)

RULING_LANDING = "2026-12-13T00:01:19Z"
RULING_SETTINGS = "2026-12-11T22:33:08Z"
CITATION = (
    f"RULING {RULING_LANDING}: factory and lab-tooling nodes belong in omnimarket when they "
    f"carry no private value; RULING {RULING_SETTINGS}: settings are read only through the "
    "injected settings store"
)

_NODES_PREFIX = "src/omnimarket/nodes/"

LAB_HOSTS = tuple("h" + digits for digits in ("051", "053", "201", "202", "101", "105"))
HOST_REGEX = re.compile(r"\b(" + "|".join(LAB_HOSTS) + r")\b")

_PRIVATE_REPOS = (
    "omninode" + "_infra",
    "omnibase" + "_internal",
    "knowledge" + "_base_internal",
    "knowledge" + "-base-internal",
    "omni" + "_home",
)
_TOKEN_PREFIXES = (
    "gh" + "[pousr]_[A-Za-z0-9]{20,}",
    "github" + "_pat_[A-Za-z0-9_]{20,}",
    "s" + "k-[A-Za-z0-9_-]{20,}",
    "AK" + "IA[0-9A-Z]{16}",
    "xo" + "x[abp]-[A-Za-z0-9-]{10,}",
    "lin" + "_api_[A-Za-z0-9]{20,}",
    "-----BEGIN [A-Z ]*PRIVATE" + " KEY-----",
)

# kind label -> pattern. The label is the word the refusal names.
_VALUE_KINDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "address",
        re.compile(
            r"(?<![\d.])(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01])|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))"
            r"\.\d{1,3}\.\d{1,3}(?![\d.]*\d)"
        ),
    ),
    (
        "account",
        re.compile(
            r"(?:/home|/Users)/(?!runner\b|user\b|<)[A-Za-z][\w.-]*|\bonex-lab-[A-Za-z0-9][\w-]*"
        ),
    ),
    ("credential", re.compile("|".join(_TOKEN_PREFIXES))),
    (
        "private repository name",
        re.compile(
            r"(?<![A-Za-z0-9])(?:" + "|".join(_PRIVATE_REPOS) + r")(?![A-Za-z0-9])"
        ),
    ),
)
_SETTING_REGEX = re.compile(r"\bos\.(?:environ|getenv)\b")


def _kinds(path: str, text: str) -> list[str]:
    found = [kind for kind, rx in _VALUE_KINDS if rx.search(text)]
    if HOST_REGEX.search(text):
        found.insert(0, "lab host name")
    if path.startswith(_NODES_PREFIX) and _SETTING_REGEX.search(text):
        found.append("setting read outside the injected settings store")
    return found


class HandlerPublicBoundaryCheck:
    """One pure decision over the lines and node packages a change adds."""

    def handle(self, request: ModelBoundaryRequest) -> ModelBoundaryResult:
        counts: dict[tuple[str, str], int] = {}
        for line in request.added_lines:
            for kind in _kinds(line.path, line.text):
                key = (line.path, kind)
                counts[key] = counts.get(key, 0) + 1
        found = [
            f"{path}: adds {n} line(s) carrying a private value ({kind}); it stays out of this public repository"
            for (path, kind), n in sorted(counts.items())
        ]
        return ModelBoundaryResult(violations=tuple(found))
