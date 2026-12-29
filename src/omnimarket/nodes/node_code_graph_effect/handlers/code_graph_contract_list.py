# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every node contract of one declared repository at one named commit (OMN-28527).

The paths come from the commit's tree and the texts from its objects, never from a working tree. A path of
the tree that was not read or does not parse makes the list partial; a repository or commit that cannot be
read, or a tree with no contract, gives an unread list. Neither ever means "nothing there".
"""

from __future__ import annotations

import re

import yaml

from omnimarket.models.model_contract_list import (
    EnumListStatus,
    ModelContractEntry,
    ModelContractList,
    ModelContractListRequest,
)
from omnimarket.nodes.node_code_graph_effect.protocols import RepoSourceError
from omnimarket.nodes.node_code_graph_effect.runtime_code_graph import (
    build_contract_source,
)

_CONTRACT = re.compile(r"^src/[^/]+/nodes/[^/]+/contract\.yaml$")


def is_node_contract(path: str) -> bool:
    return _CONTRACT.match(path) is not None


def _entry(path: str, text: str) -> ModelContractEntry | None:
    try:
        document = yaml.load(text, Loader=yaml.CSafeLoader)
    except yaml.YAMLError:
        return None
    if not isinstance(document, dict):
        return None
    name = document.get("name")
    description = document.get("description") or ""
    if not isinstance(name, str) or not isinstance(description, str):
        return None
    return ModelContractEntry(
        path=path, node=path.split("/")[-2], description=description.strip()
    )


class HandlerContractList:
    """Read the list from the source the overlay declares for the repository."""

    def handle(self, request: ModelContractListRequest) -> ModelContractList:
        try:
            source = build_contract_source(request.repository)
            paths = sorted(
                p
                for p in source.blob_paths(request.repository, request.commit)
                if is_node_contract(p)
            )
            files = source.snapshot(
                request.repository, request.commit, is_node_contract
            ).files
        except (RepoSourceError, ValueError) as exc:
            return self._unread(request, str(exc))
        if not paths:
            return self._unread(request, "the commit holds no node contract")
        entries: list[ModelContractEntry] = []
        unreadable: list[str] = []
        for path in paths:
            text = files.get(path)
            entry = None if text is None else _entry(path, text)
            if entry is None:
                unreadable.append(path)
            else:
                entries.append(entry)
        return ModelContractList(
            repository=request.repository,
            commit=request.commit,
            status=EnumListStatus.PARTIAL if unreadable else EnumListStatus.COMPLETE,
            paths=tuple(paths),
            entries=tuple(entries),
            unreadable=tuple(unreadable),
        )

    @staticmethod
    def _unread(request: ModelContractListRequest, error: str) -> ModelContractList:
        return ModelContractList(
            repository=request.repository,
            commit=request.commit,
            status=EnumListStatus.UNREAD,
            error=error,
        )


__all__ = ["HandlerContractList", "is_node_contract"]
