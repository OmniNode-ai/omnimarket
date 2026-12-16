# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The five production ports of the lab rollout scheduled effect (OMN-27589).

Every host, address, command and credential is a settings-store row read by a key name the node contract declares; none is
spelled here. The applier runs the declared apply command with the four image arguments and never an in-place verb
(set image, patch): a rollback is the same command with the previous tag set. The apply command runs with the deploy
credential, a write kubeconfig held under a key distinct from the read-only one; an unset deploy key is a
``LabRolloutConfigError`` that names it.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import shlex
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from omnimarket.models.lab_rollout.model_lab_rollout_decision import (
    ModelRoll,
    ModelWorkloadImage,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    ModelRolloutCheck,
    ModelRolloutStatusRow,
)

IMAGE_FLAGS: tuple[tuple[str, str], ...] = (
    ("--runtime-image", "image_runtime"),
    ("--api-image", "image_api"),
    ("--infra-migrate-image", "image_infra_migrate"),
    ("--cloud-migrate-image", "image_cloud_migrate"),
)


class LabRolloutConfigError(RuntimeError):
    """A settings-store key a port needs is unset or unreadable; ``key`` is the key name, never a value."""

    def __init__(self, key: str, why: str = "is not set in the settings store") -> None:
        super().__init__(f"the settings-store key {key} {why}")
        self.key = key


class LabRolloutCommandError(RuntimeError):
    """A command a port ran exited non-zero."""


class ModelCommandResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    returncode: int
    stdout: str = ""


class ProtocolLabSettingsReader(Protocol):
    def read(self, key_name: str) -> str | None: ...


class ProtocolCommandRunner(Protocol):
    def run(
        self,
        argv: tuple[str, ...],
        *,
        env: Mapping[str, str],
        stdin: str | None = None,
    ) -> ModelCommandResult: ...


class LabRolloutContext:
    """The settings reader, the key names and the command runner the five ports share."""

    def __init__(
        self,
        reader: ProtocolLabSettingsReader,
        keys: Mapping[str, str],
        runner: ProtocolCommandRunner,
    ) -> None:
        self._reader = reader
        self._keys = keys
        self._runner = runner

    def value(self, logical: str) -> str:
        key = self._keys[logical]
        raw = self._reader.read(key)
        if raw is None or not raw.strip():
            raise LabRolloutConfigError(key)
        return raw.strip()

    def run(
        self,
        argv: tuple[str, ...],
        *,
        env: Mapping[str, str] | None = None,
        stdin: str | None = None,
    ) -> str:
        result = self._runner.run(argv, env=env or {}, stdin=stdin)
        if result.returncode != 0:
            raise LabRolloutCommandError(
                f"{Path(argv[0]).name} exited {result.returncode}"
            )
        return result.stdout

    def run_with_kubeconfig(
        self,
        logical: str,
        argv: tuple[str, ...],
        *,
        stdin: str | None = None,
    ) -> str:
        """Run with a kubeconfig held in a 0600 temp file for the call only."""
        key = self._keys[logical]
        encoded = self.value(logical)
        try:
            content = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            raise LabRolloutConfigError(key, "does not hold base64") from None
        fd, name = tempfile.mkstemp(prefix="kubeconfig-")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(content)
            return self.run(argv, env={"KUBECONFIG": name}, stdin=stdin)
        finally:
            Path(name).unlink(missing_ok=True)


class RegistryTagReader:
    def __init__(self, ctx: LabRolloutContext) -> None:
        self._ctx = ctx

    def read_tags(self) -> tuple[str, ...]:
        url = self._ctx.value("registry_url").rstrip("/")
        repository = self._ctx.value("registry_repository").strip("/")
        out = self._ctx.run(
            ("curl", "--fail", "--silent", f"{url}/v2/{repository}/tags/list")
        )
        tags = json.loads(out).get("tags") or []
        return tuple(str(tag) for tag in tags)


class WorkloadReader:
    def __init__(self, ctx: LabRolloutContext) -> None:
        self._ctx = ctx

    def read_images(self, namespace: str) -> tuple[ModelWorkloadImage, ...]:
        out = self._ctx.run_with_kubeconfig(
            "read_kubeconfig",
            (
                "kubectl",
                "--namespace",
                namespace,
                "get",
                "deployments,jobs,cronjobs",
                "--output",
                "json",
            ),
        )
        images: list[ModelWorkloadImage] = []
        for item in json.loads(out).get("items", []):
            spec = item.get("spec", {})
            template = spec.get("template") or spec.get("jobTemplate", {}).get(
                "spec", {}
            ).get("template", {})
            for container in template.get("spec", {}).get("containers", []):
                image, _, tag = str(container.get("image", "")).rpartition(":")
                if image and tag:
                    images.append(ModelWorkloadImage(image=image, tag=tag))
        return tuple(images)


class DeclaredApplier:
    """Runs the declared apply command with the four images; no in-place verb."""

    def __init__(self, ctx: LabRolloutContext) -> None:
        self._ctx = ctx

    def _run(self, roll: ModelRoll, tag: str) -> None:
        command = tuple(shlex.split(self._ctx.value("apply_command")))
        argv = list(command)
        for flag, logical in IMAGE_FLAGS:
            argv += [flag, f"{self._ctx.value(logical)}:{tag}"]
        self._ctx.run_with_kubeconfig("deploy_kubeconfig", tuple(argv))

    def apply(self, roll: ModelRoll) -> None:
        self._run(roll, roll.to_tag)

    def roll_back(self, roll: ModelRoll) -> None:
        self._run(roll, roll.from_tag)


class DeclaredCheck:
    def __init__(self, ctx: LabRolloutContext) -> None:
        self._ctx = ctx

    def check(self, namespace: str) -> ModelRolloutCheck:
        argv = (*shlex.split(self._ctx.value("check_command")), namespace)
        out = self._ctx.run(argv)
        return ModelRolloutCheck.model_validate(json.loads(out))


class DeclaredStatusWriter:
    def __init__(self, ctx: LabRolloutContext) -> None:
        self._ctx = ctx

    def write(self, row: ModelRolloutStatusRow) -> None:
        argv = tuple(shlex.split(self._ctx.value("status_command")))
        self._ctx.run(argv, stdin=row.model_dump_json())


__all__: list[str] = [
    "IMAGE_FLAGS",
    "DeclaredApplier",
    "DeclaredCheck",
    "DeclaredStatusWriter",
    "LabRolloutCommandError",
    "LabRolloutConfigError",
    "LabRolloutContext",
    "ModelCommandResult",
    "ProtocolCommandRunner",
    "ProtocolLabSettingsReader",
    "RegistryTagReader",
    "WorkloadReader",
]
