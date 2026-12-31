# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""COMPUTE: write each annotated workload's CPU and memory into its manifest (OMN-28109).

A workload annotated ``omninode/runtime-resources-node`` names the node whose contract holds its containers' defaults.
Every container's ``resources`` block carries one placeholder per quantity, ``${runtime_resources.<container>.<bound>.
<resource>}``. The environment's stored quantities override the defaults. A declared memory need
without a default limit requires a stored memory limit. The renderer refuses literals, missing or
extra placeholders, undeclared containers and limits below the declared need.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import yaml
from pydantic import ValidationError

from omnimarket.handlers.operating_limits import LimitsUnreadError
from omnimarket.models.runtime_resources import (
    ModelContainerResources,
    ModelNodeResources,
    ModelRuntimeResourcesRenderRequest,
    ModelRuntimeResourcesRenderResult,
    RuntimeResourcesRefusedError,
)
from omnimarket.models.runtime_resources.model_runtime_resources_settings import (
    Bound,
    ContainerOverrides,
    Resource,
)

NODE_ANNOTATION = "omninode/runtime-resources-node"
_PLACEHOLDER_OPEN = "${runtime_resources."
_BOUNDS = ("requests", "limits")
_NODE_PACKAGE = "omnimarket.nodes."


def annotated_node(document: Any) -> str | None:
    """The node module a manifest document names for its resources, or None."""
    if not isinstance(document, dict):
        return None
    annotations = (document.get("metadata") or {}).get("annotations") or {}
    named = annotations.get(NODE_ANNOTATION)
    return None if named is None else str(named)


def _containers(document: dict[str, Any]) -> list[dict[str, Any]]:
    spec = document.get("spec") or {}
    if document.get("kind") == "CronJob":
        spec = (spec.get("jobTemplate") or {}).get("spec") or {}
    pod = (
        spec
        if document.get("kind") == "Pod"
        else (spec.get("template") or {}).get("spec") or {}
    )
    return [*(pod.get("initContainers") or []), *(pod.get("containers") or [])]


def _resolve(
    name: str,
    declared: ModelContainerResources,
    override: Mapping[Bound, Mapping[Resource, str]],
) -> ModelContainerResources:
    merged = declared.model_dump(mode="json")
    for bound, quantities in override.items():
        merged[bound] = {**merged[bound], **dict(quantities)}
    try:
        return ModelContainerResources.model_validate(merged)
    except ValidationError as exc:
        reasons = "; ".join(err["msg"] for err in exc.errors())
        raise RuntimeResourcesRefusedError(f"{name}: {reasons}") from None


def _requires_memory_limit(container: ModelContainerResources) -> bool:
    return container.need.memory is not None and container.limits.memory is None


def _fill(
    container: dict[str, Any],
    declared: ModelNodeResources,
    overrides: ContainerOverrides,
    setting_prefix: str,
) -> tuple[int, list[str]]:
    name = str(container.get("name"))
    default = declared.containers.get(name)
    if default is None:
        raise RuntimeResourcesRefusedError(
            f"the node contract declares no container {name!r}"
        )
    resolved = _resolve(name, default, overrides.get(name, {}))
    if _requires_memory_limit(resolved):
        raise LimitsUnreadError(
            "runtime_resources",
            (f"{setting_prefix}.{name}.limits.memory",),
            "the store holds no memory limit for this container",
        )
    values = {
        bound: getattr(resolved, bound).model_dump(exclude_none=True)
        for bound in _BOUNDS
    }
    expected = {
        bound: {r: f"{_PLACEHOLDER_OPEN}{name}.{bound}.{r}}}" for r in quantities}
        for bound, quantities in values.items()
        if quantities
    }
    if container.get("resources") != expected:
        raise RuntimeResourcesRefusedError(
            f"{name}: its resources block must hold exactly the placeholders of the quantities the contract "
            "declares, with no literal"
        )
    container["resources"] = {bound: dict(values[bound]) for bound in expected}
    overridden = [
        f"{name}.{bound}.{resource}"
        for bound, quantities in sorted(overrides.get(name, {}).items())
        for resource in sorted(quantities)
    ]
    return sum(len(q) for q in expected.values()), overridden


class HandlerRuntimeResourcesRender:
    """Fill a manifest's resource placeholders from the request's defaults and overrides; no I/O."""

    @staticmethod
    def node_name(module: str) -> str:
        """Only a node directly under the package may supply a contract."""
        name = module.removeprefix(_NODE_PACKAGE)
        if name == module or not name.isidentifier():
            raise RuntimeResourcesRefusedError(
                f"{module!r} is not a node of {_NODE_PACKAGE}*"
            )
        return name

    @staticmethod
    def annotated_modules(manifest: str) -> list[str]:
        """Read each annotated contract once, even across a multi-document manifest."""
        return sorted(
            {
                module
                for document in yaml.safe_load_all(manifest)
                if (module := annotated_node(document)) is not None
            }
        )

    @classmethod
    def required_memory_keys(
        cls, defaults: Mapping[str, ModelNodeResources], environment: str
    ) -> tuple[str, ...]:
        """A declared need without a limit must be satisfied by this environment's store."""
        return tuple(
            f"{environment}.{cls.node_name(module)}.{name}.limits.memory"
            for module, node in defaults.items()
            for name, container in node.containers.items()
            if _requires_memory_limit(container)
        )

    def handle(
        self, request: ModelRuntimeResourcesRenderRequest
    ) -> ModelRuntimeResourcesRenderResult:
        documents = [d for d in yaml.safe_load_all(request.manifest) if d is not None]
        filled = 0
        overridden: list[str] = []
        for document in documents:
            module = annotated_node(document)
            if module is None:
                continue
            declared = request.defaults.get(module)
            if declared is None:
                raise RuntimeResourcesRefusedError(
                    f"no runtime_resources default was given for {module}"
                )
            node = self.node_name(module)
            overrides = request.overrides.for_node(request.environment, node)
            unknown = sorted(set(overrides) - set(declared.containers))
            if unknown:
                raise RuntimeResourcesRefusedError(
                    f"the store overrides containers {unknown} that {node} does not declare"
                )
            containers = _containers(document)
            if not containers:
                raise RuntimeResourcesRefusedError(
                    f"the workload annotated {module} holds no container"
                )
            for container in containers:
                count, names = _fill(
                    container, declared, overrides, f"{request.environment}.{node}"
                )
                filled += count
                overridden.extend(names)
        rendered = yaml.safe_dump_all(documents, sort_keys=False, width=4096)
        if _PLACEHOLDER_OPEN in rendered:
            raise RuntimeResourcesRefusedError(
                "a runtime_resources placeholder was left unfilled"
            )
        return ModelRuntimeResourcesRenderResult(
            manifest=rendered, filled=filled, overridden=tuple(overridden)
        )


__all__ = ["NODE_ANNOTATION", "HandlerRuntimeResourcesRender", "annotated_node"]
