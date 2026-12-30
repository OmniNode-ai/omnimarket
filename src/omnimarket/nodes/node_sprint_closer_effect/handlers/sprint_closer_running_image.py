# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The labels of the image the ready runtime pod runs (OMN-28339).

The cluster names the image by digest; the registry holds its labels. Anything that cannot
be read, no ready pod, or ready pods running different images, is ``None``.

Where to read comes from the settings store each time (OMN-26906): the namespace, the cluster command and the
expected workloads from ``sprint_closer_running_image``, and the registry address from the name the lab rollout
declares. An unread value raises ``RunningImageSettingUnreadError``, which names the record and the field.
"""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from pydantic import SecretStr

from omnimarket.handlers.delegation_scenario_settings import (
    ProtocolSettingStore,
    SecretStoreSettingsReader,
)
from omnimarket.handlers.lab_dev_build_decision import LabDevBuildError
from omnimarket.handlers.lab_dev_build_reads import (
    HttpImageTagSource,
    ProtocolRegistryReader,
    make_fetch,
)
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_process_overlay_store,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer_running_image import (
    ModelSprintCloserRunningImage,
)

SETTING_ID = "sprint_closer_running_image"

# http or https, a host, an optional port from 1 to 65535 and an optional lone '/'.
_ADDRESS = re.compile(
    r"https?://[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?"
    r"(?::(?:[1-9][0-9]{0,3}|[1-5][0-9]{4}|6[0-4][0-9]{3}|65[0-4][0-9]{2}|655[0-2][0-9]|6553[0-5]))?/?"
)


class RunningImageSettingUnreadError(ValueError):
    """A setting of the running-image read was not read; the message names it and why."""


def read_running_image_settings() -> ModelSprintCloserRunningImage:
    """The stored record, read now: no host copy, no earlier value (OMN-28663).

    The declared store is the only source when the process declares one. With none declared it is the lane's settings
    topic, the way the run limits are read, by a reader of its own so that an earlier read does not answer.
    """
    fields = ", ".join(ModelSprintCloserRunningImage.model_fields)
    try:
        store, _inputs = resolve_process_overlay_store(own_reader=True)
        if store is None:
            raise LookupError(f"no settings store is declared (fields {fields})")
        return load_store_setting(
            SETTING_ID,
            ModelSprintCloserRunningImage,
            store=store,
            missing_message=f"the settings store holds no record (fields {fields})",
        )
    except Exception as exc:  # every failure is one answer: not read
        raise RunningImageSettingUnreadError(
            f"{SETTING_ID} not read: {exc}"[:500]
        ) from None


def parse_registry_address(value: str) -> str | None:
    """The address as http(s)://host[:port], without one trailing '/', or None for anything else."""
    if _ADDRESS.fullmatch(value) is None:
        return None
    return value.removesuffix("/")


def read_registry_address(
    name: str, folder: str, store: ProtocolSettingStore | None = None
) -> str:
    """The registry address under ``name``, the lab rollout's declared key, read from the settings store."""
    setting = f"registry_url ({name}) not read"
    reader = SecretStoreSettingsReader() if store is None else store

    def read() -> SecretStr | None:
        return asyncio.run(reader.read(folder, name))

    try:
        # A thread of its own, so that a caller inside a running event loop reads it too.
        with ThreadPoolExecutor() as pool:
            held = pool.submit(read).result()
    except Exception as exc:  # the store did not answer
        raise RunningImageSettingUnreadError(
            f"{setting}: {type(exc).__name__}"
        ) from None
    if held is None:
        raise RunningImageSettingUnreadError(f"{setting}: the store gave no value")
    address = parse_registry_address(held.get_secret_value())
    if address is None:
        raise RunningImageSettingUnreadError(
            f"{setting}: it is not http or https with a host and an optional port"
        )
    return address


def running_image(pods: Mapping[str, Any], deployment: str) -> tuple[str, str] | None:
    """The (repository, digest) every ready pod of the deployment runs; None otherwise."""
    owner = re.compile(rf"{re.escape(deployment)}-[a-z0-9]+")
    images: set[str] = set()
    for pod in pods.get("items") or ():
        meta, status = pod.get("metadata", {}), pod.get("status", {})
        if meta.get("deletionTimestamp") or not any(
            owner.fullmatch(ref.get("name", ""))
            for ref in meta.get("ownerReferences") or ()
        ):
            continue
        if not any(
            c.get("type") == "Ready" and c.get("status") == "True"
            for c in status.get("conditions") or ()
        ):
            continue
        for container in status.get("containerStatuses") or ():
            if container.get("name") == deployment:
                images.add(container.get("imageID", ""))
    if len(images) != 1:
        return None
    name, _, digest = images.pop().rpartition("@")
    repository = name.removeprefix("docker-pullable://").partition("/")[2]
    if not repository or not digest.startswith("sha256:"):
        return None
    return repository, digest


class RunningImageLabels:
    """Reads the settings, then the running image's labels, each time it is called."""

    def __init__(
        self,
        *,
        deployment: str,
        timeout_seconds: int,
        settings: Callable[[], ModelSprintCloserRunningImage],
        registry_address: Callable[[], str],
        registry: ProtocolRegistryReader | None = None,
    ) -> None:
        self._deployment = deployment
        self._timeout = timeout_seconds
        self._settings = settings
        self._registry_address = registry_address
        self._registry = registry

    def __call__(self) -> Mapping[str, str] | None:
        # The expected workloads are read and checked here; which pods count is unchanged.
        record = self._settings()
        address = self._registry_address()
        registry = self._registry or HttpImageTagSource(
            address, make_fetch(self._timeout)
        )
        try:
            answer = subprocess.run(
                [
                    record.cluster_command,
                    "get",
                    "pods",
                    "-n",
                    record.namespace,
                    "-o",
                    "json",
                ],
                capture_output=True,
                text=True,
                check=True,
                timeout=self._timeout,
            )
            image = running_image(json.loads(answer.stdout), self._deployment)
            if image is None:
                return None
            return registry.image_labels(*image)
        except (
            OSError,
            subprocess.SubprocessError,
            ValueError,
            LookupError,
            AttributeError,
            LabDevBuildError,
        ):
            return None
