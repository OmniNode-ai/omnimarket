# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Who outside a node names it or its topics: a textual reading of repository files.

A line reads a node's contract when it names the node's directory (an import, a module reference or
a path) or a topic the contract declares, before or after the change. It says where to look, not
that a change breaks the line. It reads no clock, file, network or environment.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from omnimarket.models.model_code_graph import ModelContractReader
from omnimarket.nodes.node_code_graph_effect.handlers.graph_compute import (
    CONTRACT_FILE,
    GraphRules,
    glob_regex,
)

_TOPIC = re.compile(r"onex\.[a-z0-9_-]+(?:\.[a-z0-9_-]+)*\.v[0-9]+")
_EDGE = "A-Za-z0-9_-"


def changed_contracts(changed: Iterable[str], rules: GraphRules) -> tuple[str, ...]:
    """The changed paths that are a node's contract, sorted."""
    return tuple(
        sorted(
            path
            for path in changed
            if "/" in path
            and path.rsplit("/", 1)[1] == CONTRACT_FILE
            and any(glob_regex(g).match(path) for g in rules.roots.contract_globs)
        )
    )


def contract_names(contract: str, *texts: str) -> tuple[str, ...]:
    """The topics the contract's texts declare, then the node's directory name."""
    topics = sorted({topic for text in texts for topic in _TOPIC.findall(text)})
    return (*topics, contract.rsplit("/", 2)[-2])


def outside_readers(
    contract: str,
    names: tuple[str, ...],
    files: Mapping[str, str],
    pull_request: int,
) -> tuple[ModelContractReader, ...]:
    """One reader per line outside the contract's node that names one of ``names``."""
    node_directory = contract.rsplit("/", 1)[0] + "/"
    pattern = re.compile(
        f"(?<![{_EDGE}])(?:{'|'.join(map(re.escape, names))})(?![{_EDGE}])"
    )
    found: list[ModelContractReader] = []
    for path in sorted(files):
        # A plain substring test first: these maps are whole repositories.
        if path.startswith(node_directory) or not any(n in files[path] for n in names):
            continue
        for number, line in enumerate(files[path].split("\n"), start=1):
            hits = pattern.findall(line)
            if not hits:
                continue
            # A topic says more than the node's name, so it wins on a line that has both.
            named = next((hit for hit in hits if hit != names[-1]), hits[0])
            found.append(
                ModelContractReader(
                    path=path, line=number, names=named, pull_request=pull_request
                )
            )
    return tuple(found)
