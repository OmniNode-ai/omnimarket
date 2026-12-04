# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Render and check the dev host's ``secret_store`` block and workspace config root (OMN-26464).

``onex tenant key mint --store-dev-secret`` reads the ``secret_store`` block of ``~/.onex/config.yaml``, and the
tenant commands read ``config/lab/ci_bus_lanes.yaml`` under ``$ONEX_WORKSPACE_CONFIG_ROOT``. The render returns the
whole document to pipe to ``onex bootstrap apply`` (which writes what it is piped, so every existing block rides
along); the block's values come from the overlay, and the block holds references only, never a credential value.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from omnimarket.models.secret_store import SECRET_STORE_BLOCK, load_secret_store_overlay

LANE_DECLARATION = Path("config") / "lab" / "ci_bus_lanes.yaml"
WORKSPACE_ROOT_ENV = "ONEX_WORKSPACE_CONFIG_ROOT"
_VALUE_KEYS = ("client_secret", "client_id", "password", "token")


def workspace_root_binding(root: Path) -> str:
    """The environment line that binds the workspace config root; refused when the root holds no lane declaration."""
    if not (root / LANE_DECLARATION).is_file():
        raise ValueError(f"{root} holds no {LANE_DECLARATION.as_posix()}")
    return f"{WORKSPACE_ROOT_ENV}={root}"


def render_dev_host_config(
    existing_text: str, secret_store: Mapping[str, Any], workspace_root: Path
) -> str:
    """The config document with the overlay's ``secret_store`` block added to the existing blocks."""
    for key in _VALUE_KEYS:
        if key in secret_store:
            raise ValueError(
                f"secret_store carries a credential value field {key}; use a *_ref"
            )
    if secret_store.get("environment") != "dev":
        raise ValueError("a dev host's secret_store environment must be dev")
    workspace_root_binding(workspace_root)
    document = yaml.safe_load(existing_text) or {}
    if not isinstance(document, dict):
        raise ValueError("the existing config is not a mapping")
    document[SECRET_STORE_BLOCK] = dict(secret_store)
    load_secret_store_overlay(document)
    return yaml.safe_dump(document, sort_keys=False)


def doctor_dev_host_config(
    config: Mapping[str, Any], workspace_root: Path | None
) -> list[str]:
    """Findings that fail the doctor: an absent ``secret_store`` block or an absent lane declaration."""
    found: list[str] = []
    try:
        if load_secret_store_overlay(config) is None:
            found.append("config.yaml has no secret_store block")
    except ValueError as exc:
        found.append(str(exc))
    if workspace_root is None or not (workspace_root / LANE_DECLARATION).is_file():
        found.append(
            f"no workspace config root holding {LANE_DECLARATION.as_posix()} "
            f"(${WORKSPACE_ROOT_ENV})"
        )
    return found
