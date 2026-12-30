# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings store's ``runtime_resources`` document: environment, node, container, bound, resource (OMN-28109)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AfterValidator, RootModel

from omnimarket.models.runtime_resources.model_container_resources import (
    ModelResourceQuantities,
)

Bound = Literal["requests", "limits"]
Resource = Literal["cpu", "memory"]


def _well_formed(quantities: dict[Resource, str]) -> dict[Resource, str]:
    """Refuse a CPU or memory quantity the contract default's model would refuse, so a set cannot store it."""
    ModelResourceQuantities.model_validate(quantities)
    return quantities


Quantities = Annotated[dict[Resource, str], AfterValidator(_well_formed)]
ContainerOverrides = dict[str, dict[Bound, Quantities]]


class ModelRuntimeResourcesSettings(
    RootModel[dict[str, dict[str, ContainerOverrides]]]
):
    """``{environment: {node: {container: {requests|limits: {cpu|memory: quantity}}}}}``; empty overrides nothing."""

    def for_node(self, environment: str, node: str) -> ContainerOverrides:
        return self.root.get(environment, {}).get(node, {})


__all__ = ["ContainerOverrides", "ModelRuntimeResourcesSettings"]
