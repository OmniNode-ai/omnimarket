# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Move each CronJob on an older factory or runtime image to the proven build while a branch pin holds (OMN-28116).

A roll's apply carries ``--factory-image``, and a run held by a branch pin applies nothing, so without this the CronJobs
keep their images for as long as the pin lasts. The move changes the image only and never goes backwards. It covers the
namespaces the deploy credential is asked about (``config.lab_factory_image.apply_namespaces``) and leaves every
CronJob listed ``as_declared``, which keeps the images its directory declares.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from importlib.resources import files
from typing import Any

import yaml

from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    LabRolloutCommandError,
    LabRolloutContext,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models.model_lab_factory_job_follow import (
    ModelFactoryJobFollowRequest,
    ModelFactoryJobFollowResult,
)


class HandlerLabFactoryJobFollow:
    """``kubectl set image`` on the older CronJobs of the factory apply namespaces."""

    def __init__(self, *, ctx: LabRolloutContext) -> None:
        self._ctx = ctx
        contract = files(__package__.rsplit(".", 1)[0]).joinpath("contract.yaml")
        declared = yaml.safe_load(contract.read_text(encoding="utf-8"))["config"][
            "lab_factory_image"
        ]
        self._namespaces: tuple[str, ...] = tuple(declared["apply_namespaces"])
        self._as_declared: tuple[str, ...] = tuple(declared["as_declared"])

    def handle(
        self, request: ModelFactoryJobFollowRequest
    ) -> ModelFactoryJobFollowResult:
        factory, tag = self._split(request.factory_image)
        target = self._stamp(tag)
        if target is None:
            return ModelFactoryJobFollowResult()
        runtime, _ = self._split(self._ctx.value("image_runtime"))
        moved: list[str] = []
        not_moved: list[str] = []
        for namespace in self._namespaces:
            try:
                out = self._kubectl(namespace, "get", "cronjobs", "--output", "json")
            except LabRolloutCommandError:
                not_moved.append(namespace)
                continue
            for item in json.loads(out).get("items", []):
                name = str(item.get("metadata", {}).get("name", ""))
                key = f"{namespace}/{name}"
                if key in self._as_declared:
                    continue
                older = self._older(item, {factory, runtime}, target)
                if not older:
                    continue
                try:
                    self._kubectl(
                        namespace,
                        "set",
                        "image",
                        f"cronjob/{name}",
                        *(f"{container}={image}:{tag}" for container, image in older),
                    )
                except LabRolloutCommandError:
                    not_moved.append(key)
                    continue
                moved.append(key)
        return ModelFactoryJobFollowResult(
            moved=tuple(moved), not_moved=tuple(not_moved)
        )

    def _kubectl(self, namespace: str, *args: str) -> str:
        return self._ctx.run_with_kubeconfig(
            "deploy_kubeconfig", ("kubectl", "--namespace", namespace, *args)
        )

    def _older(
        self, item: Mapping[str, Any], repositories: set[str], target: str
    ) -> list[tuple[str, str]]:
        """``(container, repository)`` for each container of the CronJob on an older build of a moved repository."""
        pod = (
            item.get("spec", {})
            .get("jobTemplate", {})
            .get("spec", {})
            .get("template", {})
            .get("spec", {})
        )
        found: list[tuple[str, str]] = []
        for container in (
            *pod.get("initContainers", []),
            *pod.get("containers", []),
        ):
            repository, tag = self._split(str(container.get("image", "")))
            current = self._stamp(tag)
            if repository in repositories and current is not None and current < target:
                found.append((str(container.get("name", "")), repository))
        return found

    @staticmethod
    def _split(image: str) -> tuple[str, str]:
        """``(repository, tag)``; a digest is dropped and an untagged reference has no tag."""
        repository, sep, tag = image.split("@", 1)[0].rpartition(":")
        if not sep or "/" in tag:
            return image.split("@", 1)[0], ""
        return repository, tag

    @staticmethod
    def _stamp(tag: str) -> str | None:
        """The UTC build stamp a tag starts with, as 14 digits; ``None`` for a tag that has none."""
        head = tag.split("-", 1)[0]
        digits = head.replace("T", "").replace("Z", "")
        if not digits.isdigit() or len(digits) < 12:
            return None
        return digits.ljust(14, "0")


__all__: list[str] = ["HandlerLabFactoryJobFollow"]
