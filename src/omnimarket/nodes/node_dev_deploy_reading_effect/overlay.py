# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay of node_dev_deploy_reading_effect: every setting of the piece 11 reading, none in code.

Found at ``<root>/node_dev_deploy_reading_effect/overlay.yaml`` under a root named in
``ONEX_SKILL_OVERLAY_ROOTS``. The package ships ``overlay.example.yaml`` with synthetic values.
The dev namespace reader (``deploy_agent``) carries contract defaults for every key but the reader command and the
namespace, deployment values read from the settings store at run time (the public boundary gate refuses them as literals here); a
reader with no command reads UNKNOWN with the cause. Every other block has no default: an absent key refuses the load.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)
from omnimarket.handlers.overlay_store.customer_path_settings import (
    declared_store_from_inputs,
)
from omnimarket.handlers.overlay_store.snapshot_document import (
    StoreSnapshotUnusableError,
    read_fresh_snapshot_overlay,
)
from omnimarket.models.model_dev_deploy_reading import ModelLineageRule
from omnimarket.nodes.node_reading_writer_effect.overlay import ModelLedgerAppendRoute

NODE_NAME = "node_dev_deploy_reading_effect"


class KeptCopyUnreadError(NodeOverlayError):
    """The process declares no settings store and the host's kept copy of the record is absent or cannot be used."""


class ModelDevDeployPublish(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str = Field(min_length=1)
    actor: str = Field(min_length=1)
    piece: int = Field(ge=1)
    publish_max_age_seconds: int = Field(ge=1)


class ModelDevDeployThresholds(BaseModel):
    """The plan's numbers: a PASS receipt within an hour of a merge, a probe inside 24 hours."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    required_lane: str = Field(min_length=1)
    receipt_deadline_seconds: int = Field(gt=0)
    probe_max_age_seconds: int = Field(gt=0)


class ModelMergeSettings(BaseModel):
    """Which merges need a receipt: first-parent commits of ``ref`` in the clone, touching a runtime path."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The variable that holds the clone's path on the host.
    clone_path_env: str = Field(min_length=1)
    ref: str = Field(min_length=1)
    lookback_seconds: int = Field(gt=0)
    #: A commit is runtime-affecting when it changes a file matching one of these (``**`` crosses directories).
    runtime_path_globs: tuple[str, ...] = Field(min_length=1)
    git_timeout_seconds: int = Field(gt=0)


class ModelReceiptSettings(BaseModel):
    """Where the lane's lab pass receipt is read: the lab runtime's lane-health projection."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    projection_url: str = Field(min_length=1)
    timeout_seconds: int = Field(gt=0)


class ModelDeployMergeRepo(BaseModel):
    """One repository whose dev merge the deploy source can read: its clone, its ref and its place in the build record."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_repo: str = Field(min_length=1)
    #: The variable that holds the clone's path on the host.
    clone_path_env: str = Field(min_length=1)
    ref: str = Field(min_length=1)
    provenance_section: Literal["siblings", "build_context"]


class ModelDeployAgentSettings(BaseModel):
    """The running dev build as the deploy source: the dev namespace's runtime deployment image tag."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The read-only kubectl wrapper's argv, e.g. ``["readonly-kubectl"]``; it reads with no exec or proxy rights.
    kubectl_command: tuple[str, ...] = ()
    #: The namespace the dev runtime runs in.
    namespace: str = Field(default="", pattern=r"^([a-z0-9]([a-z0-9-]*[a-z0-9])?)?$")
    #: The deployment whose image is the running build.
    deployment: str = Field(
        default="omninode-runtime", pattern=r"^([a-z0-9]([a-z0-9.-]*[a-z0-9])?)?$"
    )
    #: Transition only: the retired Docker deploy agent's URLs, still present in an overlay that has not been updated; never read.
    health_url: str | None = Field(default=None, exclude=True)
    queue_url: str | None = Field(default=None, exclude=True)
    timeout_seconds: int = Field(default=10, gt=0)
    #: The HTTP address of the registry the image's labels are read from; empty takes the host's registry mirror file.
    registry_url: str = ""
    #: The host's registry mirror file (the k3s agent's), which says where the image reference's registry answers.
    registry_mirrors_path: str = "/etc/rancher/k3s/registries.yaml"
    #: How long a settled namespace may leave a runtime-affecting merge out of the running build before it reads NOT WORKING.
    idle_grace_seconds: int = Field(default=7200, gt=0)
    #: Which section of the runtime's build record names the merge repository.
    provenance_section: Literal["siblings", "build_context"] = "build_context"
    #: The merge repository whose commit the image's runtime base label names.
    source_repo: str = Field(default="omnibase_infra", min_length=1)
    #: Every repository the probe-merge verb may read a merge of; the hourly reading uses ``source_repo``.
    merge_repos: tuple[ModelDeployMergeRepo, ...] = Field(
        default=(
            ModelDeployMergeRepo(
                source_repo="omnibase_infra",
                clone_path_env="ONEX_DEV_DEPLOY_SOURCE_CLONE",
                ref="origin/dev",
                provenance_section="build_context",
            ),
        ),
        min_length=1,
    )


class ModelProbeSettings(BaseModel):
    """The functional probe of the running runtime: its health answer and the commit its build recorded."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    health_url: str = Field(min_length=1)
    #: Keys from the health answer's root to the boolean that says the runtime serves.
    health_ok_path: tuple[str, ...] = Field(min_length=1)
    ssh_host_env: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    compose_project: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    provenance_service: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    provenance_path: str = Field(pattern=r"^/[A-Za-z0-9_./-]+$")
    #: Keys from the provenance file's root to the exact commit the running build was made from.
    sha_path: tuple[str, ...] = Field(min_length=1)
    timeout_seconds: int = Field(gt=0)


class ModelDrillFault(BaseModel):
    """The injected fault of a drill run: a runtime-affecting merge nobody receipted, old enough to be past its deadline."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    synthetic_merge_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    age_seconds: int = Field(gt=0)


class ModelDevDeployScheduleHost(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    scheduler: Literal["systemd-user"]
    #: The venv whose interpreter runs the installed unit, relative to the registry root (or absolute).
    venv: str = Field(min_length=1)


class ModelScheduleUnits(BaseModel):
    """The names of the two systemd user units; deployment facts, so they live here and not in the contract."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    unit_name: str = Field(min_length=1)
    drill_unit_name: str = Field(min_length=1)


class ModelDevDeployReadingOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ledger_append: ModelLedgerAppendRoute
    publish: ModelDevDeployPublish
    thresholds: ModelDevDeployThresholds
    merges: ModelMergeSettings
    #: Whether a later commit's receipt or running sha stands in for the merge's own, and the bounds of it.
    lineage: ModelLineageRule
    receipts: ModelReceiptSettings
    #: The deploy source of the reading: the lane's lab pass receipts, or the dev namespace's running image.
    source_rule: Literal["lab_pass_receipt", "deploy_agent"]
    #: The dev settings; the source of the reading when ``source_rule`` is deploy_agent.
    deploy_agent: ModelDeployAgentSettings = Field(
        default_factory=ModelDeployAgentSettings
    )
    probe: ModelProbeSettings
    #: Applied only by the drill verb, whose rows are tagged so no operational read counts them.
    drill_fault: ModelDrillFault
    injected_fault: str = Field(min_length=1)
    schedule_units: ModelScheduleUnits
    schedule_hosts: tuple[ModelDevDeployScheduleHost, ...] = ()
    unit_environment: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _shape(self) -> ModelDevDeployReadingOverlay:
        hosts = [host.name for host in self.schedule_hosts]
        if len(hosts) != len(set(hosts)):
            raise ValueError("a schedule host is declared twice")
        return self

    def overlay_hash(self) -> str:
        """Hash of what the reading depends on, so a changed threshold or source shows in the row."""
        text = json.dumps(
            {
                "thresholds": self.thresholds.model_dump(mode="json"),
                "merges": self.merges.model_dump(mode="json"),
                "lineage": self.lineage.model_dump(mode="json"),
                "receipts": self.receipts.projection_url,
                "probe": [self.probe.health_url, list(self.probe.sha_path)],
                "source_rule": self.source_rule,
                "deploy_agent": {
                    "namespace": self.deploy_agent.namespace,
                    "deployment": self.deploy_agent.deployment,
                },
                "max_age": self.publish.publish_max_age_seconds,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


def load_overlay(
    environ: Mapping[str, str] | None = None,
) -> ModelDevDeployReadingOverlay:
    return load_structured_overlay(NODE_NAME, ModelDevDeployReadingOverlay, environ)


def store_snapshot_root() -> str:
    """The folder of the host's kept copies, as this node's contract declares it."""
    text = (
        resources.files(f"omnimarket.nodes.{NODE_NAME}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return str(yaml.safe_load(text)["overlay"]["store_snapshot_root"])


def load_reading_overlay(
    environ: Mapping[str, str] | None = None, *, now: datetime | None = None
) -> ModelDevDeployReadingOverlay:
    """The reading's own settings (OMN-28342).

    A process that declares a settings store reads as :func:`load_overlay` does. One that declares none takes the host's
    kept copy of the record while it is within its bound; an absent or stale copy refuses by name, and no overlay file is
    read in its place.
    """
    if (
        declared_store_from_inputs(NODE_NAME, environ, bootstrap_overlay=True)
        is not None
    ):
        return load_overlay(environ)
    root = store_snapshot_root()
    copy = Path(root).expanduser() / NODE_NAME / "overlay.yaml"
    try:
        held = read_fresh_snapshot_overlay(
            NODE_NAME,
            ModelDevDeployReadingOverlay,
            root,
            now=datetime.now(UTC) if now is None else now,
        )
    except (StoreSnapshotUnusableError, OSError, UnicodeError) as exc:
        raise KeptCopyUnreadError(f"the kept copy {copy} is refused: {exc}") from None
    if held is None:
        raise KeptCopyUnreadError(f"the kept copy {copy} is absent")
    return held


__all__ = [
    "NODE_NAME",
    "KeptCopyUnreadError",
    "ModelDeployAgentSettings",
    "ModelDeployMergeRepo",
    "ModelDevDeployPublish",
    "ModelDevDeployReadingOverlay",
    "ModelDevDeployScheduleHost",
    "ModelDevDeployThresholds",
    "ModelDrillFault",
    "ModelMergeSettings",
    "ModelProbeSettings",
    "ModelReceiptSettings",
    "ModelScheduleUnits",
    "load_overlay",
    "load_reading_overlay",
    "store_snapshot_root",
]
