# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the settings of the host retention node: its overlay, and the paths one host row declares.

The overlay is the pinned file, else the environment pin, else what the node overlay reader finds. Both handlers of the node
ask this reading through their container; neither opens an overlay itself.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict

from omnimarket.handlers.node_overlay_reader import load_structured_overlay
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_pass import (
    describe_error,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_superseded import (
    superseded_folders,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetention,
    ModelHostRetentionOverlay,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention_settings import (
    ModelHostRetentionSettings,
    ModelHostRetentionSettingsRequest,
    RefusalError,
)

NODE_NAME = "node_host_retention_effect"
OVERLAY_ENV = "ONEX_HOST_RETENTION_OVERLAY"


class _WrittenOverlay(BaseModel):
    """The overlay as its writer spelled it, before a path is expanded."""

    model_config = ConfigDict(frozen=True, extra="allow")


def load_overlay[ModelT: BaseModel](
    model: type[ModelT], overlay_file: str = ""
) -> ModelT:
    """Read the deployment overlay: the pinned file, else the environment pin, else the overlay roots."""
    if overlay_file:
        try:
            document = yaml.safe_load(Path(overlay_file).read_text(encoding="utf-8"))
        except (OSError, UnicodeError, yaml.YAMLError) as exc:
            raise RefusalError(
                f"overlay {overlay_file} is unreadable ({describe_error(exc)})"
            ) from None
        if not isinstance(document, dict):
            raise RefusalError(
                f"overlay {overlay_file} must be a mapping, so no other overlay source is tried"
            )
        return load_structured_overlay(NODE_NAME, model, explicit=document)
    return load_structured_overlay(NODE_NAME, model, file_env=OVERLAY_ENV)


def declared_paths(row: ModelHostRetention) -> tuple[str, ...]:
    """Every path the row declares; a cold store source glob is not one."""
    paths = [age.root for age in row.age_classes]
    for group in row.runner_groups:
        for mount in group.mounts:
            try:
                paths.extend(mount.host_root_template.format(id=i) for i in group.ids)
            except (KeyError, IndexError, ValueError, AttributeError):
                raise RefusalError(
                    f"runner path {mount.host_root_template!r} is not a path template"
                ) from None
    paths.extend(cache.path for cache in row.uv_caches)
    if row.cold_store is not None and row.cold_store.archive_target is not None:
        paths.append(row.cold_store.archive_target)
    for old in row.superseded_caches:
        paths.extend(superseded_folders(old))
    return tuple(paths)


def home_written_paths(host: Mapping[str, Any]) -> tuple[str, ...]:
    paths: list[str] = []

    def add(value: Any) -> None:
        if isinstance(value, str) and value.startswith("~"):
            paths.append(value)

    def entries(value: Any) -> list[Any]:
        return value if isinstance(value, list) else []

    for entry in entries(host.get("age_classes")):
        if isinstance(entry, Mapping):
            add(entry.get("root"))
    for group in entries(host.get("runner_groups")):
        if not isinstance(group, Mapping):
            continue
        for mount in entries(group.get("mounts")):
            if isinstance(mount, Mapping):
                add(mount.get("host_root_template"))
    for entry in entries(host.get("uv_caches")):
        if isinstance(entry, Mapping):
            add(entry.get("path"))
    cold_store = host.get("cold_store")
    if isinstance(cold_store, Mapping):
        add(cold_store.get("archive_target"))
    for entry in entries(host.get("superseded_caches")):
        if isinstance(entry, Mapping):
            add(entry.get("path"))
    for key in ("lane_run_roots", "receipt_roots", "unit_roots"):
        for value in entries(host.get(key)):
            add(value)
    return tuple(paths)


class HandlerHostRetentionSettings:
    """``handle(request) -> result``: one reading of the node's settings."""

    def handle(
        self, request: ModelHostRetentionSettingsRequest
    ) -> ModelHostRetentionSettings:
        if request.declared_paths_of is not None:
            return ModelHostRetentionSettings(
                declared_paths=declared_paths(request.declared_paths_of)
            )
        if not request.written_host:
            return ModelHostRetentionSettings(
                overlay=load_overlay(ModelHostRetentionOverlay, request.overlay_file)
            )
        written = load_overlay(_WrittenOverlay, request.overlay_file).model_dump()
        overlay = ModelHostRetentionOverlay.model_validate(written)
        home: tuple[str, ...] = ()
        for host in written["hosts"]:
            if host.get("name") == request.written_host:
                home += home_written_paths(host)
        return ModelHostRetentionSettings(overlay=overlay, home_written=home)
