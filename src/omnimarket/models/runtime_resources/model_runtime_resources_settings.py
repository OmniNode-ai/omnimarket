# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings store's ``runtime_resources`` document: environment, node, container, bound, resource (OMN-28109)."""

from __future__ import annotations

from typing import Literal

from pydantic import RootModel

Bound = Literal["requests", "limits"]
Resource = Literal["cpu", "memory"]
ContainerOverrides = dict[str, dict[Bound, dict[Resource, str]]]


class ModelRuntimeResourcesSettings(
    RootModel[dict[str, dict[str, ContainerOverrides]]]
):
    """``{environment: {node: {container: {requests|limits: {cpu|memory: quantity}}}}}``; empty overrides nothing."""

    def for_node(self, environment: str, node: str) -> ContainerOverrides:
        return self.root.get(environment, {}).get(node, {})


__all__ = ["ContainerOverrides", "ModelRuntimeResourcesSettings"]
