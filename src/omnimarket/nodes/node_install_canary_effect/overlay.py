# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily trigger of node_install_canary_effect: the packaged contract's ``config.install_canary`` (OMN-22955)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.models.model_runtime_tick_schedule import (
    ModelRuntimeTickScheduleConfig,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

NODE_NAME = "node_install_canary_effect"


class ModelInstallCanaryDailyProbe(BaseModel):
    """The ``config.install_canary.probe`` block: what the daily run compares."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ref: str = Field(min_length=1)
    prefix: str = Field(min_length=1)
    max_ref_age_seconds: int = Field(gt=0)
    detail_max_chars: int = Field(gt=0)


class ModelInstallCanaryDaily(BaseModel):
    """The ``config.install_canary`` block: the daily trigger's cadence and probe."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schedule: ModelRuntimeTickScheduleConfig
    probe: ModelInstallCanaryDailyProbe


class ModelInstallCanaryPaths(BaseModel):
    """The settings store's ``node_install_canary_effect`` record: the host paths the daily run reads."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    clone: str = Field(min_length=1)
    install_dir: str = Field(min_length=1)


def daily_paths(
    environ: Mapping[str, str] | None = None,
    store: ProtocolOverlayStore | None = None,
) -> ModelInstallCanaryPaths:
    """The deployment's clone and install folder from the settings store; raises when it holds no record."""
    return load_store_setting(NODE_NAME, ModelInstallCanaryPaths, environ, store=store)


def daily_config() -> ModelInstallCanaryDaily:
    """The declared cadence and probe of the daily run."""
    section = load_packaged_contract_section(NODE_NAME, "config")
    if not isinstance(section, dict) or "install_canary" not in section:
        raise ValueError(f"{NODE_NAME}: contract has no config.install_canary section")
    return ModelInstallCanaryDaily.model_validate(section["install_canary"])


__all__: list[str] = [
    "ModelInstallCanaryDaily",
    "ModelInstallCanaryDailyProbe",
    "ModelInstallCanaryPaths",
    "daily_config",
    "daily_paths",
]
