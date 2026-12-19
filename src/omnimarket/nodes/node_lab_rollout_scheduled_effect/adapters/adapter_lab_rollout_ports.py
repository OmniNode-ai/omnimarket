# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The five production ports of the lab rollout scheduled effect (OMN-27589).

Every host, address, command and credential is a settings-store row read by a key name the node contract declares; none is
spelled here. The applier runs the declared apply command with the four image arguments and never an in-place verb
(set image, patch). Each image gets the roll's tag, and a roll whose tag one of the four repositories does not list is
refused before anything is applied, naming that repository and the tag: a merge build pushes all four under one tag
(OMN-27930), and taking an older migrate bundle for a newer runtime is how the lab lost a column on 2026-12-19. A rollback is the same command with the references the namespace ran before the roll,
read per image, never one tag applied to all four. The apply and the check run with the deploy credential, a write
kubeconfig held under a key distinct from the read-only one; an unset deploy key is a ``LabRolloutConfigError`` that
names it. The workload reader keeps only the four declared images, so a third-party image (the database, the broker,
the sign-in server) never takes part in the decision.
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


class LabRolloutBundleMissingError(LabRolloutCommandError):
    """A repository lists no image under the roll's tag; raised before anything is applied (OMN-27930)."""

    def __init__(self, repository: str, tag: str) -> None:
        super().__init__(f"{repository} lists no image tagged {tag}")
        self.repository = repository
        self.tag = tag


class ModelCommandResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    returncode: int
    stdout: str = ""
    stderr: str = ""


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
            first = next(
                (line.strip() for line in result.stderr.splitlines() if line.strip()),
                "",
            )
            raise LabRolloutCommandError(
                f"{Path(argv[0]).name} exited {result.returncode}"
                + (f": {first}" if first else "")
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


def repository_of(image: str) -> str:
    """The registry repository of an image reference without its tag: the path after a registry host, if any."""
    first, sep, rest = image.partition("/")
    if sep and ("." in first or ":" in first or first == "localhost"):
        return rest
    return image


class ImageTagReader:
    def __init__(self, ctx: LabRolloutContext) -> None:
        self._ctx = ctx

    def read_repository_tags(self, repository: str) -> tuple[str, ...]:
        url = self._ctx.value("registry_url").rstrip("/")
        out = self._ctx.run(
            (
                "curl",
                "--fail",
                "--silent",
                f"{url}/v2/{repository.strip('/')}/tags/list",
            )
        )
        tags = json.loads(out).get("tags") or []
        return tuple(str(tag) for tag in tags)

    def read_tags(self) -> tuple[str, ...]:
        return self.read_repository_tags(self._ctx.value("registry_repository"))


class WorkloadReader:
    """The tags the namespace's Deployments and CronJobs run, for the four declared images only.

    Finished Jobs are history, not what runs, so they are not read, and a Deployment scaled to zero runs nothing, so its
    pin is not read either (OMN-27834). An image of any other repository is not returned. A namespace that runs none of the declared images is an error: a reader that returns nothing would
    read as up to date.
    """

    def __init__(self, ctx: LabRolloutContext) -> None:
        self._ctx = ctx

    def declared_images(self) -> dict[str, str]:
        """The declared image reference (without tag) of each logical image."""
        return {logical: self._ctx.value(logical) for _, logical in IMAGE_FLAGS}

    def read_images(self, namespace: str) -> tuple[ModelWorkloadImage, ...]:
        declared = set(self.declared_images().values())
        out = self._ctx.run_with_kubeconfig(
            "read_kubeconfig",
            (
                "kubectl",
                "--namespace",
                namespace,
                "get",
                "deployments,cronjobs",
                "--output",
                "json",
            ),
        )
        images: list[ModelWorkloadImage] = []
        for item in json.loads(out).get("items", []):
            spec = item.get("spec", {})
            if item.get("kind") == "Deployment" and spec.get("replicas", 1) == 0:
                continue
            template = spec.get("template") or spec.get("jobTemplate", {}).get(
                "spec", {}
            ).get("template", {})
            for container in template.get("spec", {}).get("containers", []):
                image, _, tag = str(container.get("image", "")).rpartition(":")
                if image in declared and tag:
                    images.append(ModelWorkloadImage(image=image, tag=tag))
        if not images:
            raise LabRolloutCommandError(
                f"no Deployment or CronJob in {namespace} runs a declared image"
            )
        return tuple(images)


class DeclaredApplier:
    """Runs the declared apply command with the four images; no in-place verb."""

    def __init__(
        self,
        ctx: LabRolloutContext,
        tags: ImageTagReader,
        workloads: WorkloadReader,
    ) -> None:
        self._ctx = ctx
        self._tags = tags
        self._workloads = workloads
        self._before: dict[str, set[str]] = {}
        self._applied: dict[str, str] = {}

    def _resolve(self, logical: str, tag: str) -> str:
        """``tag`` when the image's repository lists it; otherwise the roll is refused naming the repository."""
        repository = repository_of(self._ctx.value(logical))
        if tag not in self._tags.read_repository_tags(repository):
            raise LabRolloutBundleMissingError(repository, tag)
        return tag

    def _running(self, namespace: str) -> dict[str, set[str]]:
        """Every tag each declared image runs in the namespace now."""
        declared = self._workloads.declared_images()
        running: dict[str, set[str]] = {}
        for image in self._workloads.read_images(namespace):
            for logical, reference in declared.items():
                if image.image == reference:
                    running.setdefault(logical, set()).add(image.tag)
        return running

    def _run(self, tags: dict[str, str]) -> None:
        command = tuple(shlex.split(self._ctx.value("apply_command")))
        argv = list(command)
        for flag, logical in IMAGE_FLAGS:
            argv += [flag, f"{self._ctx.value(logical)}:{tags[logical]}"]
        self._ctx.run_with_kubeconfig("deploy_kubeconfig", tuple(argv))

    def apply(self, roll: ModelRoll) -> None:
        self._before = self._running(roll.namespace)
        self._applied = {
            logical: self._resolve(logical, roll.to_tag) for _, logical in IMAGE_FLAGS
        }
        self._run(self._applied)

    def _rollback_tags(self, roll: ModelRoll) -> dict[str, str]:
        """The tag each image goes back to: the one the apply replaced, never one a workload outside the overlay kept.

        A workload the overlay does not carry keeps its old tag through the apply, so the oldest tag the namespace ran
        before the roll can belong to it (the dev-bus delegation Deployment held the runtime at an older build than
        onex-api, and rolling back to it left the pair in the version skew the apply script refuses). The tags that
        stopped running because of the apply belong to the overlay's own workloads; the oldest of those is the target.
        When the apply replaced nothing, the newest tag the image ran before is the overlay's.
        """
        if not self._before:
            return {
                logical: self._resolve(logical, roll.from_tag)
                for _, logical in IMAGE_FLAGS
            }
        now = self._running(roll.namespace)
        targets: dict[str, str] = {}
        for _, logical in IMAGE_FLAGS:
            before = self._before.get(logical, set())
            replaced = before - now.get(logical, set())
            if replaced:
                targets[logical] = sorted(replaced)[0]
            elif before:
                targets[logical] = sorted(before)[-1]
            else:
                targets[logical] = self._applied[logical]
        return targets

    def roll_back(self, roll: ModelRoll) -> None:
        self._run(self._rollback_tags(roll))


class FileRollHold:
    """The held roll as one JSON file; a missing, unreadable or malformed file holds nothing."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> ModelRoll | None:
        try:
            return ModelRoll.model_validate_json(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def write(self, roll: ModelRoll | None) -> None:
        if roll is None:
            self._path.unlink(missing_ok=True)
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        staged = self._path.with_name(self._path.name + ".tmp")
        staged.write_text(roll.model_dump_json(), encoding="utf-8")
        staged.replace(self._path)


class DeclaredCheck:
    def __init__(self, ctx: LabRolloutContext) -> None:
        self._ctx = ctx

    def check(self, namespace: str) -> ModelRolloutCheck:
        argv = (*shlex.split(self._ctx.value("check_command")), namespace)
        out = self._ctx.run_with_kubeconfig("deploy_kubeconfig", argv)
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
    "FileRollHold",
    "ImageTagReader",
    "LabRolloutBundleMissingError",
    "LabRolloutCommandError",
    "LabRolloutConfigError",
    "LabRolloutContext",
    "ModelCommandResult",
    "ProtocolCommandRunner",
    "ProtocolLabSettingsReader",
    "WorkloadReader",
    "repository_of",
]
