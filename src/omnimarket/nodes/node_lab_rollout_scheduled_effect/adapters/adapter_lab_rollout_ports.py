# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The five production ports of the lab rollout scheduled effect (OMN-27589).

Every host, address, command and credential is a settings-store row read by a key name the node contract declares; none is
spelled here. The applier runs the declared apply command with the four image arguments. Its one in-place verb is
``kubectl set image``, for a workload on the runtime image that the apply left behind and no rollout exception names: it
follows the roll, so a member created live needs no declaration, and a rollback gives it back its own before-tag. Each image gets the roll's tag, and a roll whose tag one of the four repositories does not list is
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
import fcntl
import json
import os
import re
import shlex
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from omnimarket.models.lab_rollout.model_lab_rollout_decision import (
    ModelRoll,
    ModelWorkloadImage,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.failure_lines import (
    failure_summary,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_apply_words import (
    HandlerApplyWords,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    ModelApplyWords,
    ModelCronJobPin,
    ModelDeploymentReadiness,
    ModelFailedRollAlarm,
    ModelLabBranchPin,
    ModelLabBranchWorkload,
    ModelLabRollWait,
    ModelPinAlarm,
    ModelRolloutCheck,
    ModelRolloutStatusRow,
)

IMAGE_FLAGS: tuple[tuple[str, str], ...] = (
    ("--runtime-image", "image_runtime"),
    ("--api-image", "image_api"),
    ("--infra-migrate-image", "image_infra_migrate"),
    ("--cloud-migrate-image", "image_cloud_migrate"),
)


# The ConfigMap the deployment overlay applies on every roll (OMN-27589): each key is a Deployment that stays on its own
# build and each value is why. A name with no reason is not an exception.
EXCEPTIONS_CONFIGMAP = "rollout-exceptions"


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

    def optional(self, logical: str) -> str:
        """The value of a key that may be unset; an unset or blank row reads as the empty string."""
        raw = self._reader.read(self._keys[logical])
        return "" if raw is None else raw.strip()

    def run(
        self,
        argv: tuple[str, ...],
        *,
        env: Mapping[str, str] | None = None,
        stdin: str | None = None,
    ) -> str:
        result = self._runner.run(argv, env=env or {}, stdin=stdin)
        if result.returncode != 0:
            # The lines that name the failure (the apply script ends on its FATAL line), from stderr, else stdout.
            named = failure_summary(result.stderr) or failure_summary(result.stdout)
            raise LabRolloutCommandError(
                f"{Path(argv[0]).name} exited {result.returncode}"
                + (f": {named}" if named else "")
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


def _condition_flag(condition: Mapping[str, object] | None) -> bool | None:
    """A Deployment condition as a flag; ``None`` when the Deployment reports none."""
    return None if condition is None else str(condition.get("status")) == "True"


class ModelRuntimeContainer(BaseModel):
    """One container of a Deployment or CronJob that runs the declared runtime image."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str
    name: str
    container: str
    image: str
    tag: str


class WorkloadReader:
    """The tags the namespace's Deployments and CronJobs run, for the four declared images only.

    Finished Jobs are history, not what runs, so they are not read, and a Deployment scaled to zero runs nothing, so its
    pin is not read either (OMN-27834). A Deployment the overlay declares, with a reason, as staying on its own build
    (``EXCEPTIONS_CONFIGMAP``, OMN-27589) is an intended exception and is not read: a branch build under test would
    otherwise read as a workload every roll left behind. An unreadable declaration is an error, never an empty one.
    An image of any other repository is not returned. A namespace that runs none of the declared images is an error: a reader that returns nothing would
    read as up to date.
    """

    def __init__(self, ctx: LabRolloutContext) -> None:
        self._ctx = ctx

    def declared_images(self) -> dict[str, str]:
        """The declared image reference (without tag) of each logical image."""
        return {logical: self._ctx.value(logical) for _, logical in IMAGE_FLAGS}

    def declared_exceptions(self, namespace: str) -> frozenset[str]:
        """The Deployments the overlay declares as staying on their own build, each with a reason."""
        out = self._ctx.run_with_kubeconfig(
            "read_kubeconfig",
            (
                "kubectl",
                "--namespace",
                namespace,
                "get",
                "configmap",
                EXCEPTIONS_CONFIGMAP,
                "--ignore-not-found",
                "--output",
                "json",
            ),
        )
        if not out.strip():
            return frozenset()
        data = json.loads(out).get("data") or {}
        return frozenset(
            str(name) for name, reason in data.items() if str(reason).strip()
        )

    def read_runtime_containers(
        self, namespace: str
    ) -> tuple[ModelRuntimeContainer, ...]:
        """Every container on the declared runtime image, over the same workloads ``read_images`` reads."""
        runtime = self._ctx.value("image_runtime")
        return tuple(
            ModelRuntimeContainer(
                kind=kind, name=name, container=container, image=image, tag=tag
            )
            for kind, name, container, image, tag in self._read_containers(namespace)
            if image == runtime
        )

    def read_images(self, namespace: str) -> tuple[ModelWorkloadImage, ...]:
        declared = set(self.declared_images().values())
        images = tuple(
            ModelWorkloadImage(image=image, tag=tag)
            for _, _, _, image, tag in self._read_containers(namespace)
            if image in declared
        )
        if not images:
            raise LabRolloutCommandError(
                f"no Deployment or CronJob in {namespace} runs a declared image"
            )
        return images

    def _read_containers(
        self, namespace: str
    ) -> Iterator[tuple[str, str, str, str, str]]:
        """Kind, workload, container, image and tag of every tagged container that takes part in a roll.

        A Deployment scaled to zero and a declared rollout exception take no part.
        """
        exceptions = self.declared_exceptions(namespace)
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
        for item in json.loads(out).get("items", []):
            kind = str(item.get("kind", ""))
            name = str(item.get("metadata", {}).get("name", ""))
            spec = item.get("spec", {})
            if kind == "Deployment" and spec.get("replicas", 1) == 0:
                continue
            if name in exceptions:
                continue
            template = spec.get("template") or spec.get("jobTemplate", {}).get(
                "spec", {}
            ).get("template", {})
            for container in template.get("spec", {}).get("containers", []):
                image, _, tag = str(container.get("image", "")).rpartition(":")
                if tag:
                    yield kind, name, str(container.get("name", "")), image, tag

    def read_readiness(self, namespace: str) -> tuple[ModelDeploymentReadiness, ...]:
        """The readiness of every Deployment the roll's apply would wait on.

        A Deployment scaled to zero, one the overlay declares as an exception and one the settings store lists as retired
        from the lab (``retired_deployments``, comma separated, optional) are skipped.
        """
        exceptions = self.declared_exceptions(namespace) | frozenset(
            part.strip()
            for part in self._ctx.optional("retired_deployments").split(",")
            if part.strip()
        )
        out = self._ctx.run_with_kubeconfig(
            "read_kubeconfig",
            (
                "kubectl",
                "--namespace",
                namespace,
                "get",
                "deployments",
                "--output",
                "json",
            ),
        )
        found: list[ModelDeploymentReadiness] = []
        for item in json.loads(out).get("items", []):
            name = str(item.get("metadata", {}).get("name", ""))
            desired = int(item.get("spec", {}).get("replicas", 1))
            if desired == 0 or name in exceptions:
                continue
            status = item.get("status", {})
            ready = int(status.get("readyReplicas") or 0)
            conditions = {str(c.get("type")): c for c in status.get("conditions") or []}

            available = _condition_flag(conditions.get("Available"))
            progressing = _condition_flag(conditions.get("Progressing"))
            reason = f"{ready}/{desired} replicas ready"
            for kind in ("Available", "Progressing"):
                cond = conditions.get(kind)
                if cond is not None and str(cond.get("reason", "")):
                    reason += f"; {kind}={cond.get('status')} {cond.get('reason')}"
            found.append(
                ModelDeploymentReadiness(
                    name=name,
                    ready_replicas=ready,
                    desired_replicas=desired,
                    available=available,
                    progressing=progressing,
                    reason=reason,
                )
            )
        return tuple(found)


_NODE_MODULE = re.compile(r"omnimarket\.nodes\.(node_[a-z0-9_]+)")


class CronJobPinReader:
    """Every image each CronJob of one namespace pins, init containers included, with the nodes its command names
    (OMN-28116)."""

    def __init__(self, ctx: LabRolloutContext) -> None:
        self._ctx = ctx

    def read_pins(self, namespace: str) -> tuple[ModelCronJobPin, ...]:
        out = self._ctx.run_with_kubeconfig(
            "read_kubeconfig",
            (
                "kubectl",
                "--namespace",
                namespace,
                "get",
                "cronjobs",
                "--output",
                "json",
            ),
        )
        pins: dict[ModelCronJobPin, None] = {}
        for item in json.loads(out).get("items", []):
            name = str(item.get("metadata", {}).get("name", ""))
            job = item.get("spec", {}).get("jobTemplate", {}).get("spec", {})
            pod = job.get("template", {}).get("spec", {})
            for container in (
                *pod.get("initContainers", []),
                *pod.get("containers", []),
            ):
                reference, _, digest = str(container.get("image", "")).partition("@")
                image, _, tag = reference.rpartition(":")
                if not image or "/" in tag:
                    # No tag: a digest alone still names the image, so its CronJob is not skipped.
                    image, tag = reference, digest
                if image and tag:
                    run = [*container.get("command", []), *container.get("args", [])]
                    nodes = _NODE_MODULE.findall(" ".join(str(part) for part in run))
                    pin = ModelCronJobPin(
                        namespace=namespace,
                        cronjob=name,
                        image=image,
                        tag=tag,
                        nodes=tuple(sorted(set(nodes))),
                    )
                    pins[pin] = None
        return tuple(pins)


class FactoryImageReader:
    """The factory image of one build, only when the registry lists it and the deploy credential can place it.

    The apply's ``--factory-image`` writes CronJobs in namespaces outside the lane, and it fails the whole run when its
    credential may not. So the right is asked first: without it the image is not passed and the lane rolls as before.
    """

    def __init__(
        self,
        ctx: LabRolloutContext,
        tags: ImageTagReader,
        *,
        repository_name: str,
        apply_namespaces: tuple[str, ...],
    ) -> None:
        self._ctx = ctx
        self._tags = tags
        self._name = repository_name
        self._namespaces = apply_namespaces

    def _reference(self) -> str:
        """The factory image reference without a tag: its own setting, else beside the runtime image."""
        declared = self._ctx.optional("image_factory")
        if declared:
            return declared
        parent, sep, _ = self._ctx.value("image_runtime").rpartition("/")
        return f"{parent}{sep}{self._name}"

    def _may(self, verb: str, namespace: str) -> bool:
        try:
            out = self._ctx.run_with_kubeconfig(
                "deploy_kubeconfig",
                (
                    "kubectl",
                    "auth",
                    "can-i",
                    verb,
                    "cronjobs.batch",
                    "--namespace",
                    namespace,
                ),
            )
        except LabRolloutCommandError:
            return False
        return out.strip() == "yes"

    def resolve(self, tag: str) -> tuple[str | None, str]:
        reference = self._reference()
        repository = repository_of(reference)
        try:
            listed = tag in self._tags.read_repository_tags(repository)
        except LabRolloutCommandError:
            listed = False
        if not listed:
            return None, f"the registry lists no factory image {repository}:{tag}"
        denied = [
            namespace
            for namespace in self._namespaces
            if not all(self._may(verb, namespace) for verb in ("list", "patch"))
        ]
        if denied:
            return None, (
                f"the deploy credential may not patch CronJobs in {', '.join(denied)},"
                f" so factory image {tag} was not passed"
            )
        return f"{reference}:{tag}", f"factory image {tag} passed to the apply"


class FileFailedRollAlarm:
    """The failed-roll alarm as one JSON file; a missing or malformed file records none."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> ModelFailedRollAlarm:
        try:
            return ModelFailedRollAlarm.model_validate_json(
                self._path.read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return ModelFailedRollAlarm()

    def write(self, alarm: ModelFailedRollAlarm | None) -> None:
        if alarm is None:
            self._path.unlink(missing_ok=True)
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        staged = self._path.with_name(self._path.name + ".tmp")
        staged.write_text(alarm.model_dump_json(), encoding="utf-8")
        staged.replace(self._path)


class FilePinAlarm:
    """The last old-pin alarm as one JSON file; a missing or malformed file records none."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> ModelPinAlarm | None:
        try:
            return ModelPinAlarm.model_validate_json(
                self._path.read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return None

    def write(self, alarm: ModelPinAlarm | None) -> None:
        if alarm is None:
            self._path.unlink(missing_ok=True)
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        staged = self._path.with_name(self._path.name + ".tmp")
        staged.write_text(alarm.model_dump_json(), encoding="utf-8")
        staged.replace(self._path)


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
        self._before: dict[str, Counter[str]] = {}
        self._applied: dict[str, str] = {}
        self._followed: list[ModelRuntimeContainer] = []
        self._factory: str | None = None

    def _resolve(self, logical: str, tag: str) -> str:
        """``tag`` when the image's repository lists it; otherwise the roll is refused naming the repository."""
        repository = repository_of(self._ctx.value(logical))
        if tag not in self._tags.read_repository_tags(repository):
            raise LabRolloutBundleMissingError(repository, tag)
        return tag

    def _running(self, namespace: str) -> dict[str, Counter[str]]:
        """Every tag each declared image runs in the namespace now, with how many containers run it."""
        declared = self._workloads.declared_images()
        running: dict[str, Counter[str]] = {}
        for image in self._workloads.read_images(namespace):
            for logical, reference in declared.items():
                if image.image == reference:
                    running.setdefault(logical, Counter())[image.tag] += 1
        return running

    def resolve(self, logical: str, tag: str) -> str:
        """The tag the declared apply gives ``logical`` for a roll to ``tag`` (see ``_resolve``)."""
        return self._resolve(logical, tag)

    def apply_tags(self, tags: Mapping[str, str]) -> None:
        """Run the declared apply command with one tag per declared image (a branch deploy and its rollback)."""
        self._run(dict(tags))

    def _run(self, tags: dict[str, str], factory_image: str | None = None) -> None:
        handler = HandlerApplyWords()
        checked = handler.handle(
            ModelApplyWords(
                command=self._ctx.value("apply_command"),
                images=tuple(
                    (flag, f"{self._ctx.value(logical)}:{tags[logical]}")
                    for flag, logical in IMAGE_FLAGS
                ),
                factory_image=factory_image,
            )
        )
        self._ctx.run_with_kubeconfig("deploy_kubeconfig", checked.argv)

    def apply(self, roll: ModelRoll, factory_image: str | None = None) -> None:
        self._followed = []
        self._factory = None
        self._before = self._running(roll.namespace)
        self._applied = {
            logical: self._resolve(logical, roll.to_tag) for _, logical in IMAGE_FLAGS
        }
        self._run(self._applied, factory_image)
        # Kept only once the apply succeeded: a rollback after a failed apply must not depend on the step that failed.
        self._factory = factory_image
        self._follow(roll)

    def _set_image(
        self, namespace: str, target: ModelRuntimeContainer, tag: str
    ) -> None:
        """Move one container to ``tag``: the image only, never the workload's other settings."""
        self._ctx.run_with_kubeconfig(
            "deploy_kubeconfig",
            (
                "kubectl",
                "--namespace",
                namespace,
                "set",
                "image",
                f"{target.kind.lower()}/{target.name}",
                f"{target.container}={target.image}:{tag}",
            ),
        )

    def _follow(self, roll: ModelRoll) -> None:
        """Move each runtime container the apply left behind to the tag the apply gave the runtime image (OMN-27589).

        A follower's tag is taken out of what the apply is measured against, so a rollback never gives the whole
        namespace the older build one follower was left on.
        """
        tag = self._applied["image_runtime"]
        behind = [
            found
            for found in self._workloads.read_runtime_containers(roll.namespace)
            if found.tag != tag
        ]
        own = self._before.get("image_runtime", Counter()) - Counter(
            found.tag for found in behind
        )
        if own:
            self._before["image_runtime"] = own
        for found in behind:
            self._set_image(roll.namespace, found, tag)
            self._followed.append(found)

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
            before = set(self._before.get(logical, ()))
            replaced = before - set(now.get(logical, ()))
            if replaced:
                targets[logical] = sorted(replaced)[0]
            elif before:
                targets[logical] = sorted(before)[-1]
            else:
                targets[logical] = self._applied[logical]
        return targets

    def roll_back(self, roll: ModelRoll) -> None:
        """The declared apply at the before-tags, then each follower back at its own, even when the apply is refused."""
        targets = self._rollback_tags(roll)
        followed, self._followed = self._followed, []
        try:
            self._run(targets, self._factory)
        finally:
            for found in followed:
                self._set_image(roll.namespace, found, found.tag)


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


class FileBranchPin:
    """The branch pin as one JSON file; a missing, unreadable or malformed file pins nothing."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> ModelLabBranchPin | None:
        try:
            return ModelLabBranchPin.model_validate_json(
                self._path.read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return None

    def write(self, pin: ModelLabBranchPin | None) -> None:
        if pin is None:
            self._path.unlink(missing_ok=True)
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        staged = self._path.with_name(self._path.name + ".tmp")
        staged.write_text(pin.model_dump_json(), encoding="utf-8")
        staged.replace(self._path)


class FileRollWait:
    """The roll hold as one JSON file. No file holds nothing; a file that does not load raises, so a mistyped record
    stops the roll and is named instead of being rolled over."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> ModelLabRollWait | None:
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        return ModelLabRollWait.model_validate_json(text)

    def clear(self) -> None:
        self._path.unlink(missing_ok=True)


class RollLockBusyError(RuntimeError):
    """Another run holds the namespace's roll lock."""


@contextmanager
def roll_lock(
    path: Path,
    wait_seconds: float,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Iterator[None]:
    """Hold the one roll lock of a state directory, so a scheduled roll and a branch deploy never apply at once.

    Waits up to ``wait_seconds`` (0 tries once) and raises ``RollLockBusyError`` when another run still holds it.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as handle:
        deadline = clock() + wait_seconds
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if clock() >= deadline:
                    raise RollLockBusyError(f"{path} is held by another run") from None
                sleep(5.0)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class RuntimeDeploymentReader:
    """Every Deployment of the namespace with replicas that runs the declared runtime image, read with the deploy credential."""

    def __init__(self, ctx: LabRolloutContext) -> None:
        self._ctx = ctx

    def read(self, namespace: str) -> tuple[ModelLabBranchWorkload, ...]:
        runtime = self._ctx.value("image_runtime")
        out = self._ctx.run_with_kubeconfig(
            "deploy_kubeconfig",
            (
                "kubectl",
                "--namespace",
                namespace,
                "get",
                "deployments",
                "--output",
                "json",
            ),
        )
        found: list[ModelLabBranchWorkload] = []
        for item in json.loads(out).get("items", []):
            spec = item.get("spec", {})
            replicas = int(spec.get("replicas", 1))
            if replicas == 0:
                continue
            status = item.get("status", {})
            for container in (
                spec.get("template", {}).get("spec", {}).get("containers", [])
            ):
                image, _, tag = str(container.get("image", "")).rpartition(":")
                if image == runtime and tag:
                    found.append(
                        ModelLabBranchWorkload(
                            name=str(item.get("metadata", {}).get("name", "")),
                            tag=tag,
                            replicas=replicas,
                            ready=int(status.get("readyReplicas") or 0),
                            updated=int(status.get("updatedReplicas") or 0),
                        )
                    )
                    break
        return tuple(found)

    def ready_status(
        self, namespace: str, deployment: str, port: int, path: str
    ) -> int:
        """The HTTP status the runtime answers on its own readiness path, read inside its pod; 0 when it does not answer."""
        probe = (
            "import socket\n"
            "try:\n"
            f"    c = socket.create_connection((None, {port}), timeout=10)\n"
            f"    c.sendall(b'GET {path} HTTP/1.0\\r\\nHost: pod\\r\\n\\r\\n')\n"
            "    print(int(c.recv(64).split()[1]))\n"
            "except Exception:\n"
            "    print(0)\n"
        )
        out = self._ctx.run_with_kubeconfig(
            "deploy_kubeconfig",
            (
                "kubectl",
                "--namespace",
                namespace,
                "exec",
                f"deployment/{deployment}",
                "--",
                "/app/.venv/bin/python",
                "-c",
                probe,
            ),
        )
        lines = out.strip().splitlines()
        try:
            return int(lines[-1]) if lines else 0
        except ValueError:
            return 0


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
    "CronJobPinReader",
    "DeclaredApplier",
    "DeclaredCheck",
    "DeclaredStatusWriter",
    "FactoryImageReader",
    "FileBranchPin",
    "FileFailedRollAlarm",
    "FilePinAlarm",
    "FileRollHold",
    "FileRollWait",
    "ImageTagReader",
    "LabRolloutBundleMissingError",
    "LabRolloutCommandError",
    "LabRolloutConfigError",
    "LabRolloutContext",
    "ModelCommandResult",
    "ProtocolCommandRunner",
    "ProtocolLabSettingsReader",
    "RollLockBusyError",
    "RuntimeDeploymentReader",
    "WorkloadReader",
    "repository_of",
    "roll_lock",
]
