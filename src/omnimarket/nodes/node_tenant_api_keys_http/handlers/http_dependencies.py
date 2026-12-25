# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Contract loading for the tenant API keys mount: routes, key header and prefix, database variable name."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from omnimarket.nodes.node_tenant_api_keys_http.models.model_tenant_api_keys_http import (
    ModelTenantApiKeysRoute,
)

CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contract.yaml"
OVERLAY_ID = "node_tenant_api_keys_http"


@dataclass(frozen=True)
class ApiKeySettings:
    header: str
    prefix: str
    name_min_length: int
    name_max_length: int
    default_limit: int
    max_limit: int
    dsn_env: str


def load_contract() -> dict[str, Any]:
    raw = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("tenant api keys contract must be a mapping")
    return raw


def load_routes() -> list[ModelTenantApiKeysRoute]:
    """The routes this mount serves, read from the contract."""
    return [
        ModelTenantApiKeysRoute.model_validate(route)
        for route in load_contract()["http_routes"]
    ]


def load_settings() -> ApiKeySettings:
    contract = load_contract()
    config = contract["config"]
    return ApiKeySettings(
        header=config["api_key"]["header"],
        prefix=config["api_key"]["prefix"],
        name_min_length=int(config["name"]["min_length"]),
        name_max_length=int(config["name"]["max_length"]),
        default_limit=int(config["pagination"]["default_limit"]),
        max_limit=int(config["pagination"]["max_limit"]),
        dsn_env=contract["tenant_identity"]["database"]["dsn_env"],
    )


__all__: list[str] = [
    "CONTRACT_PATH",
    "OVERLAY_ID",
    "ApiKeySettings",
    "load_contract",
    "load_routes",
    "load_settings",
]
