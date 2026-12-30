# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a roll may apply: new schema steps wait for the day's restored database backup (OMN-27589).

An image brings no new schema steps when its layers are unchanged, or when the declared paths gained or changed no file
between the two revisions it was built from. A source that cannot be compared counts as bringing new steps.

Only then are backups read. The rolled namespace declares the databases in one ConfigMap: each data entry is a name and
a JSON object with the ``namespace``, ``job_label`` and ``container`` of its backup Jobs. Each needs a Job that
succeeded that day and whose log holds a line it prints only after its restore was read back. A namespace with no
declaration waits.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from importlib import resources
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    LabRolloutCommandError,
    LabRolloutContext,
    repository_of,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_merged_lag import (
    commit_of_tag,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    ModelBackupRequirement,
    ModelLabSchemaBackupSettings,
    ModelSchemaBackupRequest,
    ModelSchemaBackupResult,
    ModelSchemaSource,
)

_COMMIT = re.compile(r"[0-9a-f]{7,40}")
_MANIFEST_TYPES = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)


class HandlerSchemaBackupGate:
    """Name the new schema steps of a roll and the backups of the day it still waits for."""

    def __init__(
        self,
        *,
        ctx: LabRolloutContext,
        registry_root: Path | None,
        settings: ModelLabSchemaBackupSettings | None = None,
    ) -> None:
        self._ctx = ctx
        self._registry_root = registry_root
        self._settings = settings or self.declared_settings()

    @staticmethod
    def declared_settings() -> ModelLabSchemaBackupSettings:
        """The node contract's ``config.lab_schema_backup`` block."""
        contract = yaml.safe_load(
            resources.files("omnimarket.nodes.node_lab_rollout_scheduled_effect")
            .joinpath("contract.yaml")
            .read_text()
        )
        return ModelLabSchemaBackupSettings.model_validate(
            contract["config"]["lab_schema_backup"]
        )

    def handle(self, request: ModelSchemaBackupRequest) -> ModelSchemaBackupResult:
        new_steps = tuple(
            step
            for source in self._settings.schema_sources
            if (step := self._new_steps(source, request))
        )
        if not new_steps:
            return ModelSchemaBackupResult()
        try:
            declared = self._declared(request.namespace)
        except Exception as exc:
            why = f"the backup declaration could not be read ({type(exc).__name__})"
            return ModelSchemaBackupResult(
                new_steps=new_steps, missing=(why,), unreadable=True
            )
        if not declared:
            why = (
                f"no database backup is declared for namespace {request.namespace}"
                f" (ConfigMap {self._settings.declaration_configmap})"
            )
            return ModelSchemaBackupResult(new_steps=new_steps, missing=(why,))
        day = request.at.astimezone(ZoneInfo(self._settings.day_timezone)).date()
        missing: list[str] = []
        unreadable = False
        for requirement in declared:
            why, unread = self._missing(requirement, day)
            if why:
                missing.append(f"{requirement.name}: {why}")
                unreadable = unreadable or unread
        return ModelSchemaBackupResult(
            new_steps=new_steps, missing=tuple(missing), unreadable=unreadable
        )

    def _registry(self, path: str) -> dict[str, Any]:
        """One JSON document of the registry the settings store names."""
        url = self._ctx.value("registry_url").rstrip("/")
        accept = f"Accept: {_MANIFEST_TYPES}"
        flags = ("curl", "--fail", "--silent", "--location", "--header", accept)
        loaded = json.loads(self._ctx.run((*flags, f"{url}/v2/{path}")))
        if not isinstance(loaded, dict):
            raise ValueError("the registry answered with no object")
        return loaded

    def _image(self, logical: str, tag: str) -> tuple[list[str], dict[str, str]]:
        """The layer digests and labels of one image of the roll."""
        repository = repository_of(self._ctx.value(logical)).strip("/")
        manifest = self._registry(f"{repository}/manifests/{tag}")
        entries = manifest.get("manifests")
        if isinstance(entries, list):
            digest = next(
                entry["digest"]
                for entry in entries
                if entry.get("platform", {}).get("os") != "unknown"
            )
            manifest = self._registry(f"{repository}/manifests/{digest}")
        layers = manifest.get("layers")
        config = manifest.get("config")
        if not isinstance(layers, list) or not isinstance(config, dict):
            raise ValueError("the manifest names no layers or config")
        blob = self._registry(f"{repository}/blobs/{config.get('digest')}")
        inner = blob.get("config")
        labels = inner.get("Labels") if isinstance(inner, dict) else None
        return [str(layer["digest"]) for layer in layers], dict(labels or {})

    @staticmethod
    def _revision(
        source: ModelSchemaSource, labels: dict[str, str], tag: str
    ) -> str | None:
        """The commit the image was built from: its revision label, else the tag's when the source allows it."""
        value = labels.get(source.revision_label, "")
        if _COMMIT.fullmatch(value):
            return value
        return commit_of_tag(tag) if source.revision_from_tag else None

    def _changed(self, source: ModelSchemaSource, old: str, new: str) -> list[str]:
        """The files under the source's paths that ``new`` added or changed; raises when the clone cannot tell."""
        if self._registry_root is None or source.clone_name is None:
            raise LabRolloutCommandError("no clone to compare the revisions in")
        git = ("git", "-C", str(self._registry_root / source.clone_name))
        for sha in (old, new):
            self._ctx.run((*git, "cat-file", "-e", f"{sha}^{{commit}}"))
        diff = ("diff", "--name-only", "--diff-filter=AMR", old, new, "--")
        return self._ctx.run((*git, *diff, *source.paths)).splitlines()

    def _new_steps(
        self, source: ModelSchemaSource, request: ModelSchemaBackupRequest
    ) -> str:
        """The new schema steps one image of the roll brings, in words; the empty string for none."""
        try:
            old_layers, old_labels = self._image(source.image, request.from_tag)
            new_layers, new_labels = self._image(source.image, request.to_tag)
            if old_layers and old_layers == new_layers:
                return ""
            if source.clone_name is None:
                return f"{source.image}: its bundle changed"
            before = self._revision(source, old_labels, request.from_tag)
            after = self._revision(source, new_labels, request.to_tag)
            if before is None or after is None:
                return f"{source.image}: no source revision to compare"
            if before == after:
                return ""
            changed = self._changed(source, before, after)
        except Exception as exc:
            return f"{source.image}: schema steps unreadable ({type(exc).__name__})"
        if not changed:
            return ""
        return f"{source.image}: {len(changed)} schema files ({changed[0]})"

    def _declared(self, namespace: str) -> tuple[ModelBackupRequirement, ...]:
        """The databases the rolled namespace declares; none when it holds no declaration."""
        out = self._ctx.run_with_kubeconfig(
            "read_kubeconfig",
            (
                "kubectl",
                "--namespace",
                namespace,
                "get",
                "configmap",
                self._settings.declaration_configmap,
                "--ignore-not-found",
                "--output",
                "json",
            ),
        )
        data = json.loads(out).get("data", {}) if out.strip() else {}
        return tuple(
            ModelBackupRequirement(name=name, **json.loads(value))
            for name, value in sorted(data.items())
        )

    def _missing(
        self, requirement: ModelBackupRequirement, day: date
    ) -> tuple[str, bool]:
        """Why this database has no restored backup of ``day`` (empty when it has one), and whether a read failed."""
        zone = ZoneInfo(self._settings.day_timezone)
        kubectl = ("kubectl", "--namespace", requirement.namespace)
        try:
            out = self._ctx.run_with_kubeconfig(
                "read_kubeconfig",
                (
                    *kubectl,
                    "get",
                    "jobs",
                    "--selector",
                    f"app.kubernetes.io/name={requirement.job_label}",
                    "--output",
                    "json",
                ),
            )
            finished = sorted(
                (
                    (done, str(item["metadata"]["name"]))
                    for item in json.loads(out).get("items", [])
                    if (status := item.get("status", {})).get("succeeded")
                    and (stamp := status.get("completionTime"))
                    and (done := datetime.fromisoformat(stamp)).astimezone(zone).date()
                    == day
                ),
                reverse=True,
            )
        except Exception as exc:
            return f"its backup Jobs could not be read ({type(exc).__name__})", True
        if not finished:
            return f"no backup Job completed on {day.isoformat()}", False
        unread = ""
        for _, name in finished:
            try:
                log = self._ctx.run_with_kubeconfig(
                    "read_kubeconfig",
                    (
                        *kubectl,
                        "logs",
                        f"job/{name}",
                        "--container",
                        requirement.container,
                        f"--tail={self._settings.log_tail_lines}",
                    ),
                )
            except Exception as exc:
                unread = type(exc).__name__
                continue
            if any(
                re.search(line, log, re.MULTILINE)
                for line in self._settings.restore_lines
            ):
                return "", False
        if unread:
            return f"no restore line could be read ({unread})", True
        return f"no Job of {day.isoformat()} read its restore back", False


__all__: list[str] = ["HandlerSchemaBackupGate"]
