# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Settings of the lab copy lease: the contract's ``settings_defaults``, overridden key by key.

The settings store's record of this node replaces each key it holds. A process that declares no
store keeps the defaults; a declared store that does not answer refuses the pass.
"""

from __future__ import annotations

from collections.abc import Mapping
from importlib import resources

import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_declared_overlay_store,
)
from omnimarket.models.overlay_documents.model_lab_copy_lease_overlay import (
    ModelLabCopyLeaseOverlay,
)
from omnimarket.nodes.node_lab_copy_lease_effect.models import (
    ModelLabCopyLeaseSettings,
)

NODE_NAME = "node_lab_copy_lease_effect"
_PACKAGE = f"omnimarket.nodes.{NODE_NAME}"


def contract_defaults() -> dict[str, object]:
    """The ``settings_defaults`` block of this node's packaged contract."""
    raw = yaml.safe_load(
        resources.files(_PACKAGE).joinpath("contract.yaml").read_text(encoding="utf-8")
    )
    return dict(raw["settings_defaults"])


def load_settings(
    environ: Mapping[str, str] | None = None, *, explicit: object | None = None
) -> ModelLabCopyLeaseSettings:
    """The contract defaults with the keys of ``explicit``, else of the store's record, on top."""
    # The process's own inputs name the settings store; no setting of this node is read from them.
    env = scrub_git_location_env() if environ is None else environ
    document = ModelLabCopyLeaseOverlay()
    store = None if explicit is not None else resolve_declared_overlay_store(env)
    if explicit is not None or store is not None:
        document = load_store_setting(
            NODE_NAME,
            ModelLabCopyLeaseOverlay,
            env,
            explicit=explicit,
            store=store,
            default=document,
        )
    return ModelLabCopyLeaseSettings.model_validate(
        contract_defaults()
        | document.model_dump(exclude={"schema_version"}, exclude_none=True)
    )
