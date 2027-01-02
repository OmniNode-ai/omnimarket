# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The RSD version of a ticket and its launch lines, and the settings that decide them (OMN-28202).

``node_rsd_version_compute`` is the node; the lane queue fill writes the same lines into each job's launch text. The
settings are the node contract's ``config`` with the ``rsd_version`` document of the settings store over it, read by
``load_store_setting``: the store the process declares, else the contract alone; no file is opened. A declared store that
does not answer, or a document that is not valid, refuses and never reads as the default.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from importlib.resources import files
from typing import TYPE_CHECKING

import yaml

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.models.rsd_version.model_rsd_version import (
    ModelRsdSettings,
    ModelRsdSettingsOverride,
    ModelRsdVersionRequest,
    ModelRsdVersionResult,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

OVERLAY_ID = "rsd_version"
VERSION_LINE_PREFIX = "rsd-version: "
NODE_PACKAGE = "omnimarket.nodes.node_rsd_version_compute"


def contract_default_settings() -> ModelRsdSettings:
    return ModelRsdSettings.model_validate(
        yaml.safe_load((files(NODE_PACKAGE) / "contract.yaml").read_bytes())["config"]
    )


def load_rsd_settings(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelRsdSettings:
    """The settings in force now. Read on every call, so a changed setting needs no deploy."""
    changed = load_store_setting(
        OVERLAY_ID,
        ModelRsdSettingsOverride,
        environ,
        store=store,
        default=ModelRsdSettingsOverride(),
    ).model_dump(exclude_none=True)
    if not changed:
        logging.warning("rsd_version: no stored record was read; no job is control")
    return ModelRsdSettings.model_validate(
        {**contract_default_settings().model_dump(), **changed}
    )


def decide_rsd_version(request: ModelRsdVersionRequest) -> ModelRsdVersionResult:
    """The ticket's last digit under the digit rule; with the split off, every ticket that is not control is 1.1."""
    settings = request.settings
    digit, names = int(request.ticket[-1]), settings.version_names
    if digit in settings.digit_rule.control:
        version = names.control
    elif settings.split_enabled and digit in settings.digit_rule.v2:
        version = names.v2
    else:
        version = names.v11
    lines = [f"{VERSION_LINE_PREFIX}{version}"]
    if version == names.v2 and request.code_job:
        lines += settings.v2_steps.replace("<ticket>", request.ticket).splitlines()
    return ModelRsdVersionResult(
        ticket=request.ticket, version=version, launch_lines=tuple(lines)
    )
